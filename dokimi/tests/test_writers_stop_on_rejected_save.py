# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A rejected incremental save stops the run and keeps the paid results as they were.

The save used to sit inside the per-question ``try``: the validation error turned the paid,
good result into an error record, the handler saved again, and the pool still ran (and paid
for) every queued question before the error surfaced.
"""

from __future__ import annotations

import json
import re
import time
from unittest.mock import Mock, patch

import pytest

from dokimi.artifacts import ArtifactValidationError
from tests.waiting import poll_until

# question_id 1.5 is neither a string nor an integer: arms.v1 and eval.v1 reject it


def _ids():
    return ["q0", 1.5, "q2", "q3", "q4", "q5"]


def _hold_q0_until_rejected(out, qid, concurrency):
    """With two workers, q0 waits until the bad question's save was rejected, so the run is
    deterministic: only the two questions already in flight can be paid for."""
    if concurrency > 1 and qid == "q0":
        rejected = out.with_name(out.name + ".rejected")
        poll_until(rejected.exists, 5, interval=0.01)
        time.sleep(0.2)  # timing-ok: the time a run that went on would use to start a queued question


def _judge_run(tmp_path, concurrency):
    from dokimi.eval.judge import Judge

    calls = []

    # The judge refuses a malformed answers record before any call, so the bad id
    # comes from the evaluation it writes: the answer for "q1" is written as 1.5.
    def evaluate(library_name, answer):
        qid = 1.5 if answer.question_id == "q1" else answer.question_id
        calls.append(qid)
        _hold_q0_until_rejected(out, qid, concurrency)
        return {"question_id": qid, "question_text": "t", "delta": 0}

    out = tmp_path / "eval.json"
    answers = [{"question_id": i if i != 1.5 else "q1", "question_text": "t"} for i in _ids()]
    with patch("dokimi.eval.judge.Invoker", Mock()), \
         patch("dokimi.eval.judge.LANGCHAIN_AVAILABLE", True):
        judge = Judge()
        with patch.object(judge, "_evaluate_answer_pair", side_effect=evaluate), \
             pytest.raises(ArtifactValidationError, match="question_id"):
            judge.evaluate_answers("lib", answers, concurrency=concurrency, output_path=out)
    return calls, out


def test_a_rejected_save_stops_the_run_and_keeps_the_paid_results(tmp_path):
    calls, out = _judge_run(tmp_path, 1)
    assert calls == ["q0", 1.5]  # nothing is paid for after the rejected save
    kept = json.loads((tmp_path / (out.name + ".rejected")).read_text(encoding="utf-8"))["evaluations"]
    assert [r["question_id"] for r in kept] == ["q0", 1.5]
    assert not any(r.get("error") for r in kept)  # the paid result is not rewritten as an error
    assert [r["question_id"] for r in json.loads(out.read_text(encoding="utf-8"))["evaluations"]] == ["q0"]


def test_a_rejected_save_under_concurrency_does_not_pay_for_the_queue(tmp_path):
    calls, _ = _judge_run(tmp_path, 2)
    assert sorted(map(str, calls)) == ["1.5", "q0"]


def _answers_generate_run(tmp_path, monkeypatch, concurrency):
    """``answers generate`` over :func:`_ids`; with two workers q0's answers wait until 1.5's checkpoint is refused."""
    import threading

    import dokimi.eval.arm_runner
    from dokimi.commands import answers
    from dokimi.commands.arms import _Partial
    from dokimi.records import RecordError
    from tests.answers_command_helpers import _args, _stub_generate

    _stub_generate(monkeypatch, tmp_path, questions=[{"id": i, "question": f"Question {i}?"} for i in _ids()])
    refused, asked = threading.Event(), []
    real_save = _Partial.save

    def save(self, output):
        try:
            real_save(self, output)
        except BaseException:
            refused.set()
            raise

    def call(**kwargs):
        asked.append(kwargs["prompt"])
        if concurrency > 1 and "Question q0?" in kwargs["prompt"]:
            poll_until(refused.is_set, 5, interval=0.01)
            time.sleep(0.2)  # timing-ok: the time a run that went on would use to start a queued question
        return "an answer", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    monkeypatch.setattr(_Partial, "save", save)
    monkeypatch.setattr(dokimi.eval.arm_runner, "llm_call_with_usage", call)
    out = tmp_path / "answers.json"
    with pytest.raises(RecordError, match="question_id must be a string or an integer, got 1.5"):
        answers.cmd_answers_generate(_args(output=str(out), concurrency=concurrency))
    assert not out.exists()
    return asked


def test_answers_generate_stops_at_a_rejected_checkpoint_and_keeps_what_came_before(
        tmp_path, monkeypatch, capsys):
    asked = _answers_generate_run(tmp_path, monkeypatch, 1)
    assert len(asked) == 4 and not any("Question q2?" in p for p in asked)  # q0 and 1.5, both arms; nothing after
    partial = tmp_path / "answers.partial.json"
    assert [r["question_id"] for r in json.loads(partial.read_text(encoding="utf-8"))["answers"]] == ["q0"]
    assert f"1 answered questions are kept in {partial}" in capsys.readouterr().err


def test_answers_generate_under_concurrency_does_not_pay_for_the_queue_after_a_rejected_checkpoint(
        tmp_path, monkeypatch):
    asked = _answers_generate_run(tmp_path, monkeypatch, 2)
    assert sorted(re.search(r"Question (\S+)\?", p).group(1) for p in asked) == ["1.5", "1.5", "q0"]
    # q0's first arm was in flight; its second arm and the queued questions are not paid for after the refusal.
