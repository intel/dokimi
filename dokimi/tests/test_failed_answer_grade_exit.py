# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An answer or grade call that raised makes `content novelty probe` and `analyze` exit 1 after the result is written (#1598).

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The call is an ERRORED
run, as before; a reply that names no verdict, or is no JSON, is not a failed call and exits 0.
"""

from __future__ import annotations

import json

import pytest

from dokimi import llm
from dokimi.novelty.client import LLMClient
from dokimi.novelty.measure import ERRORED, _grade
from dokimi.novelty.probes import Probe
from tests.failed_call_helpers import Unforeseen, _analyze_argv, _probe_argv, _respond, _run


def _is_answer(prompt: str) -> bool:
    return prompt.startswith(("Question:", "Reference material:"))


def _is_grade(prompt: str) -> bool:
    return "Grade the RESPONSE" in prompt


def _responding(stage, nth: int = 2, *, raises: Exception | None = None, reply: str | None = None):
    """The ``nth`` prompt of ``stage`` raises ``raises``, or gets ``reply``; every other prompt gets its usual reply."""
    seen: list[str] = []
    usual = _respond(nth=99)

    def respond(request):
        prompt = llm.prompt_text(request)
        if stage(prompt):
            seen.append(prompt)
            if len(seen) == nth:
                if raises is not None:
                    raise raises
                return reply
        return usual(request)

    return respond


@pytest.mark.parametrize("stage, label", [(_is_answer, "answer call"), (_is_grade, "grade call")])
def test_novelty_probe_with_a_raised_answer_or_grade_call_writes_probes_json_and_exits_1(
        tmp_path, monkeypatch, capsys, stage, label):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _responding(stage, raises=Unforeseen("the provider broke"))) == 1
    assert json.loads((tmp_path / "probes.json").read_text(encoding="utf-8"))["paired"]
    err = capsys.readouterr().err
    assert f"1 answer/grade call(s) failed (last error: {label}: Unforeseen: the provider broke)" in err


@pytest.mark.parametrize("stage, label", [(_is_answer, "answer call"), (_is_grade, "grade call")])
def test_a_transport_raising_value_error_is_a_failed_answer_or_grade_call(tmp_path, monkeypatch, capsys, stage, label):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _responding(stage, raises=ValueError("provider failure"))) == 1
    assert f"(last error: {label}: ValueError: provider failure)" in capsys.readouterr().err


@pytest.mark.parametrize("reply", ['{"verdict": null}', '{"why": "no verdict key"}', "not json at all"])
def test_a_grade_reply_that_names_no_verdict_is_no_failed_call_and_exits_0(tmp_path, monkeypatch, reply):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _responding(_is_grade, reply=reply)) == 0
    assert (tmp_path / "probes.json").exists()


def test_an_empty_answer_is_an_errored_run_and_no_failed_call(tmp_path, monkeypatch):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _responding(_is_answer, reply="")) == 0


def test_novelty_probe_without_a_raised_call_exits_0(tmp_path, monkeypatch):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _respond(nth=99)) == 0


def test_novelty_analyze_with_a_raised_answer_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    argv = _analyze_argv(tmp_path)
    assert _run(monkeypatch, argv, _responding(_is_answer, raises=Unforeseen("the provider broke"))) == 1
    assert (tmp_path / "out" / "novelty.v1.json").exists()
    assert "1 answer/grade call(s) failed (last error: answer call: Unforeseen: the provider broke)" in (
        capsys.readouterr().err)


def test_novelty_analyze_with_a_grade_reply_naming_no_verdict_exits_0(tmp_path, monkeypatch):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(_is_grade, reply='{"verdict": null}')) == 0


def _broken_judge() -> LLMClient:
    def transport(prompt, system):
        raise Unforeseen("down")

    return LLMClient(model="j", transport=transport)


def test_grade_reports_a_raised_call_only_to_a_caller_that_asks():
    probe = Probe(atom_id="a1", kind="original", question="q", expected="e")
    failed: list[str] = []
    assert _grade(probe, "r", _broken_judge(), failed) == ERRORED
    assert failed == ["grade call: Unforeseen: down"]
    assert _grade(probe, "r", _broken_judge()) == ERRORED


def test_a_failed_call_message_is_one_line():
    probe = Probe(atom_id="a1", kind="original", question="q", expected="e")
    failed: list[str] = []

    def transport(prompt, system):
        raise Unforeseen("first line\r\nsecond   line\n\n  third")

    assert _grade(probe, "r", LLMClient(model="j", transport=transport), failed) == ERRORED
    assert failed == ["grade call: Unforeseen: first line second line third"]


def test_the_last_failed_call_is_the_last_job_whichever_worker_ends_last():
    import threading

    from dokimi.novelty import measure

    first_failed_last = threading.Event()
    second_done = threading.Event()

    def transport(prompt, system):
        if "question one" in prompt:
            assert second_done.wait(10)
            first_failed_last.set()
            raise Unforeseen("job one")
        second_done.set()
        raise Unforeseen("job two")

    probes = [Probe(atom_id="a1", kind="original", question="question one", expected="e"),
              Probe(atom_id="a2", kind="original", question="question two", expected="e")]
    result = measure.run_measurement([], probes, "artifact", answerer=LLMClient(model="a", transport=transport),
                                     judge=LLMClient(model="j"), arms=("full",), concurrency=2)
    assert first_failed_last.is_set()
    assert result.failed_calls == ["answer call: Unforeseen: job one", "answer call: Unforeseen: job two"]


def test_a_grade_reply_cut_at_the_output_ceiling_is_no_failed_call():
    from dokimi.metrics.usage import UsageRecord

    probe = Probe(atom_id="a1", kind="original", question="q", expected="e")
    cut = LLMClient(model="j", transport=lambda prompt, system: ('{"verdict": "corr', UsageRecord(truncated=True)))
    failed: list[str] = []
    assert _grade(probe, "r", cut, failed) == ERRORED
    assert failed == []
