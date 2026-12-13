# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unsupported arms checkpoints stay available for inspection but cannot seed a rerun."""

import json

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
from dokimi import llm_cli
from dokimi.artifacts import ArtifactValidationError, load_artifact, validate_artifact
from dokimi.eval.arms_checkpoint import checkpoint_setup, fingerprint
from dokimi.files import InputError
from dokimi.skills import load_skill
from dokimi.treatments.arms import BaselineTreatment, DocTreatment, SkillAgentTreatment
from dokimi.treatments.tools import ViewSkillTool
from tests.cli_refusal import refusal
from tests.test_arm_runner_incremental import _arms_argv, _run


@pytest.mark.parametrize("session_turns, message", [(2, "session runs cannot be resumed"), (None, "cannot be fingerprinted")])
def test_unsupported_runs_cannot_seed_a_resume(tmp_path, capsys, session_turns, message):
    config = {"session_turns": session_turns, "model": "gpt-4o", "provider": "openai"}
    arm = BaselineTreatment() if session_turns is not None else DocTreatment(None, reranker=object())
    questions = [{"id": "q1", "question": "How do I call this API?"}]
    assert checkpoint_setup(config, [arm], questions, None) == (None, None)
    assert capsys.readouterr() == ("", "")

    checkpoint = tmp_path / "arms.partial.json"
    checkpoint.write_text(json.dumps({
        "schema_version": "arms.v1",
        "arms": [arm.name],
        "answers": [],
        "partial": {"questions_requested": 1, "questions_recorded": 0, "resume_fingerprint": "sha256:" + "0" * 64},
    }), encoding="utf-8")
    with pytest.raises(InputError, match=rf"--resume-from .*{message}"):
        checkpoint_setup(config, [arm], questions, checkpoint)


def test_answer_identity_ignores_judge_and_report_settings():
    config = {"session_turns": None, "model": "gpt-4o", "provider": "openai", "judge_context": "arm"}
    changed = {"judge": True, "judge_model": "different", "judge_provider": "different",
               "judge_temperature": 0.25, "judge_panel": "accuracy", "stats_correction": "bh"}
    arms = [BaselineTreatment()]
    questions = [{"id": "q1", "question": "How do I call this API?"}]
    assert fingerprint(config, arms, questions) == fingerprint(config | changed, arms, questions)
    assert fingerprint(config, arms, questions) != fingerprint(config | {"judge_context": "baseline"}, arms, questions)


def test_skill_identity_and_tool_ignore_git_metadata(tmp_path):
    config = {"session_turns": None, "model": "gpt-4o", "provider": "openai"}
    questions = [{"id": "q1", "question": "How do I call this API?"}]
    (tmp_path / "SKILL.md").write_text("---\nname: skill\ndescription: Demo\n---\nRead references.\n", encoding="utf-8")
    resource = tmp_path / "reference.md"
    resource.write_text("reference\n", encoding="utf-8")
    before = fingerprint(config, [SkillAgentTreatment(load_skill(tmp_path))], questions)

    metadata = tmp_path / ".git"
    metadata.mkdir()
    (metadata / "index").write_bytes(b"new index")
    (metadata / "internal.md").write_text("not skill content", encoding="utf-8")
    skill = load_skill(tmp_path)

    assert fingerprint(config, [SkillAgentTreatment(skill)], questions) == before
    assert skill.resources == [resource]
    assert "outside the skill directory" in ViewSkillTool(skill).call(file=".git/internal.md")


@pytest.mark.parametrize("count, identity", [
    ("many", "sha256:" + "0" * 64), (-1, "sha256:" + "0" * 64),
    (1, {"x": 1}), (1, "not-a-digest"),
])
def test_arms_schema_rejects_malformed_resume_fields(count, identity):
    with pytest.raises(ArtifactValidationError):
        validate_artifact("arms", {
            "schema_version": "arms.v1", "arms": ["baseline"], "answers": [], "resumed_questions": count,
            "partial": {"questions_requested": 1, "questions_recorded": 0, "resume_fingerprint": identity},
        })


def test_a_provider_stop_keeps_a_checkpoint_that_resume_continues(tmp_path, monkeypatch, capsys):
    # A usage limit is the common interruption: each stopped attempt, first or resumed, keeps the
    # questions it holds in a checkpoint that --resume-from accepts, and names it.
    calls = []

    def stopping_at(call):
        def fake(prompt, model, provider="openai", **kw):
            calls.append(prompt)
            if len(calls) == call:
                raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
            return f"answer {len(calls)}", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)

    source = None
    for stop_call, run in ((5, "run"), (3, "run-2")):  # each attempt writes a run directory of its own
        calls.clear()
        stopping_at(stop_call)  # q2's first arm, then (resumed at q2) q3's first arm
        args = _arms_argv(tmp_path, run=run)
        with refusal() as exc:
            _run(args if source is None else [*args, "--resume-from", str(source)])
        assert exc.code == 1
        source = tmp_path / run / "arms.v1.partial.json"
        assert f"kept in {source})" in capsys.readouterr().err
        assert "terminated" in json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))
    calls.clear()
    stopping_at(0)
    _run([*_arms_argv(tmp_path, run="run-3"), "--resume-from", str(source)])
    result = load_artifact("arms", tmp_path / "arms.json")
    assert len(calls) == 2 and result["resumed_questions"] == 3 and "terminated" not in result
