# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Replay observable transitions from the formal models through the Python entry points."""

from threading import Event
from types import SimpleNamespace

from dokimi.eval import arm_runner
from dokimi.eval.arm_runner import ArmRunner
from dokimi.skills import load_skill
from dokimi.treatments import BaselineTreatment, SkillTreatment


def test_arm_artifact_preserves_input_order_when_futures_arrive_out_of_order(monkeypatch, demo_skill):
    first_record_saved = Event()
    snapshots = []

    def answer(prompt, **_):
        if "Question q1?" in prompt:
            assert first_record_saved.wait(10)
        return "answer", {}

    def observe_records(records):
        snapshots.append([row["question_id"] for row in records])
        first_record_saved.set()

    monkeypatch.setattr(arm_runner, "llm_call_with_usage", answer)
    monkeypatch.setattr(arm_runner, "as_completed", lambda futures: reversed(list(futures)))
    runner = ArmRunner([BaselineTreatment(), SkillTreatment(load_skill(demo_skill))])
    questions = [{"id": q, "question": f"Question {q}?"} for q in ("q1", "q2")]
    judge = SimpleNamespace(score_answer=lambda **_: {"aggregate": 70})

    records = runner.run("oneTBB", questions, concurrency=2, on_record=observe_records)
    evaluations = runner.judge(judge, "oneTBB", records, concurrency=2)
    output = runner.build_output("oneTBB", records, evaluations)

    assert snapshots == [["q2"], ["q1", "q2"]]
    assert [row["question_id"] for row in output["answers"]] == ["q1", "q2"]
    assert [row["question_id"] for row in output["evaluations"]] == ["q1", "q2"]
