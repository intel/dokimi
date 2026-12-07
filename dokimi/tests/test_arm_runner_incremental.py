# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An arms run keeps what it has paid for when the process dies before its save (#228 step 4).

After each answered question the run rewrites ``<out stem>.partial.json``, an ``arms.v1`` file with
a ``partial`` block; the whole run's save removes it. The readers refuse the partial file.
The contract: docs/evaluating-treatments.md, the paragraph "While it answers ..." under Quick start.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
import dokimi.eval.arms_run as arms_run
from dokimi import records
from dokimi.artifacts import load_artifact, stamp, validate_artifact
from dokimi.caching import RESPONSE_CACHE_ENV
from dokimi.cli import build_parser
from dokimi.commands.arms import _Partial
from dokimi.treatments import BaselineTreatment
from dokimi.treatments.base import AgentConfig, Treatment
from dokimi.files import InputError
from tests.cli_refusal import refusal

PROJECT = Path(__file__).resolve().parents[1]
QUESTIONS = [{"id": f"q{i}", "question": f"How do I do thing {i}?"} for i in range(4)]
ARMS = "baseline,profile:" + str(PROJECT / "data" / "agent_profiles" / "concise_expert.md")

# The child answers through a fake model and dies (no cleanup, no save) on the call after `limit`.
_KILLED_CHILD = """
import os, sys
import dokimi.eval.arm_runner as arm_runner
calls, limit = [], int(sys.argv[1])
def fake(prompt, model, provider="openai", **kw):
    calls.append(prompt)
    if len(calls) > limit:
        os._exit(137)
    return "answer %d" % len(calls), {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
arm_runner.llm_call_with_usage = fake
from dokimi.cli import main
sys.argv = ["cli.py", *sys.argv[2:]]
main()
"""


def _questions(tmp_path: Path) -> Path:
    path = tmp_path / "q.json"
    path.write_text(json.dumps(QUESTIONS), encoding="utf-8")
    return path


def _arms_argv(tmp_path: Path, *extra: str, arms: str = ARMS) -> list[str]:
    return ["arms", "run", "--product", "onedal", "--questions", str(_questions(tmp_path)),
            "--arm", arms, "--concurrency", "1",
            "--out", str(tmp_path / "arms.json"), "--out-md", str(tmp_path / "arms.md"), *extra]


def _fake_llm(monkeypatch) -> list:
    calls = []

    def fake(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        return f"answer {len(calls)}", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    return calls


class _FakeJudge:
    model = "fake-judge"
    provider = "fake-provider"
    temperature = None
    prompt_sha256 = "sha256:fake"

    def score_answer(self, library_name, question, answer, context="", ground_truth=None):
        return {"aggregate": 50 + len(answer) % 7, "correctness": 3}


def _run(argv: list[str]) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


def test_a_killed_run_leaves_its_answered_questions_in_a_valid_partial_file(tmp_path):
    # Killed (os._exit, as SIGKILL or the OOM killer) on the first call of the third question:
    # two questions of two arms were paid for.
    finished = tmp_path / "arms.json"
    finished.write_text('{"an earlier": "finished run"}', encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(PROJECT)}
    proc = subprocess.run([sys.executable, "-c", _KILLED_CHILD, "4", *_arms_argv(tmp_path)],
                          cwd=PROJECT, env=env, capture_output=True, text=True, timeout=120)

    assert proc.returncode == 137, proc.stderr
    assert finished.read_text(encoding="utf-8") == '{"an earlier": "finished run"}'  # never replaced
    partial = tmp_path / "arms.partial.json"
    data = json.loads(partial.read_text(encoding="utf-8"))
    validate_artifact("arms", data)
    assert data["partial"].pop("resume_fingerprint").startswith("sha256:")
    assert data["partial"] == {"questions_requested": 4, "questions_recorded": 2}
    assert [a["question_id"] for a in data["answers"]] == ["q0", "q1"]
    assert [a["arms"]["baseline"]["answer"] for a in data["answers"]] == ["answer 1", "answer 3"]
    assert data["cost_summary"]["baseline"]["total_tokens"] == 30  # the spend so far
    assert "evaluations" not in data and "summary" not in data


def test_rerunning_with_the_response_cache_reuses_paid_answers(tmp_path, monkeypatch, fake_llm):
    monkeypatch.setenv(RESPONSE_CACHE_ENV, str(tmp_path / "cache"))
    argv = _arms_argv(tmp_path)
    fake_llm.push(*(f"answer {i}" for i in range(1, 9)))
    save = _Partial.save

    def save_then_stop(checkpoint, output):
        save(checkpoint, output)
        raise RuntimeError("interrupted after saving")

    with monkeypatch.context() as patch:
        patch.setattr(_Partial, "save", save_then_stop)
        with pytest.raises(RuntimeError, match="interrupted after saving"):
            _run(argv)
    partial = tmp_path / "arms.partial.json"
    kept = json.loads(partial.read_text(encoding="utf-8"))
    assert kept["partial"]["questions_recorded"] == 1
    assert len(fake_llm.requests) == 2

    _run(argv)

    saved = json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))
    assert len(fake_llm.requests) == 8
    assert len(saved["answers"]) == len(QUESTIONS)
    assert ["answer 1", "answer 2"] == [arm["answer"] for arm in saved["answers"][0]["arms"].values()]
    assert all(arm["replayed"] for arm in saved["answers"][0]["arms"].values())
    assert all(not arm["replayed"] for row in saved["answers"][1:] for arm in row["arms"].values())
    assert json.loads(partial.read_text(encoding="utf-8")) == kept


def _partial_file(tmp_path: Path) -> Path:
    path = tmp_path / "arms.partial.json"
    path.write_text(json.dumps({
        "schema_version": "arms.v1", "arms": ["baseline"], "baseline_arm": "baseline",
        "partial": {"questions_requested": 4, "questions_recorded": 1},
        "answers": [{"question_id": "q0", "question_text": "?", "arms": {"baseline": {"answer": "a"}}}],
    }), encoding="utf-8")
    return path


REFUSAL = "is the partial file of a run that did not finish: 1 of 4 questions answered"


def test_the_record_reader_refuses_a_partial_file(tmp_path):
    with pytest.raises(records.RecordError, match=REFUSAL):
        records.load(_partial_file(tmp_path))


def test_load_artifact_refuses_a_partial_arms_file(tmp_path):
    with pytest.raises(InputError, match=REFUSAL):
        load_artifact("arms", _partial_file(tmp_path))


def test_headroom_and_plugin_delta_exit_2_on_a_partial_file(tmp_path, capsys):
    partial = str(_partial_file(tmp_path))
    with refusal() as exc:
        _run(["eval", "headroom", partial, partial])
    assert exc.code == 2
    with refusal() as exc:
        _run(["arms", "plugin-delta", "--baseline", partial, "--plugin-json", partial])
    assert exc.code == 2
    assert capsys.readouterr().err.count(REFUSAL) == 2


def test_a_crash_mid_run_keeps_the_questions_answered_in_the_partial_file(tmp_path, monkeypatch):
    # A non-RunStopped exception (a bug, say) on the third question ends the run before its save;
    # the question queued behind it is still answered, as on main, and now kept.
    calls = _fake_llm(monkeypatch)
    real_record = arm_runner_mod.question_record

    def record(library_name, q, qid, *a, **k):
        if qid == "q2":
            raise RuntimeError("boom")
        return real_record(library_name, q, qid, *a, **k)

    monkeypatch.setattr(arm_runner_mod, "question_record", record)
    with pytest.raises(RuntimeError, match="boom"):
        _run(_arms_argv(tmp_path))

    assert len(calls) == 8
    assert not (tmp_path / "arms.json").exists()
    data = json.loads((tmp_path / "arms.partial.json").read_text(encoding="utf-8"))
    assert data["partial"].pop("resume_fingerprint").startswith("sha256:")
    assert data["partial"] == {"questions_requested": 4, "questions_recorded": 3}
    assert [a["question_id"] for a in data["answers"]] == ["q0", "q1", "q3"]


def _normalized(data: dict) -> dict:
    """*data* without the fields a second run cannot reproduce: the save time and the arms' timings."""
    data = json.loads(json.dumps(data))
    data.pop("generated_at")
    for rec in data["answers"]:
        for cell in rec["arms"].values():
            cell.pop("elapsed_sec")
            cell["metrics"].pop("latency_sec", None)
    return data


def test_a_finished_run_saves_the_same_file_as_without_partial_saves(tmp_path, monkeypatch):
    # The characterization: the whole run's file is what run_prepared returns with no partial
    # saves (main's path), byte for byte past the timings; the partial file is gone.
    monkeypatch.setattr(arms_run, "_build_judge", lambda config: _FakeJudge())
    _fake_llm(monkeypatch)
    judged = ["--judge", "--judge-provider", "openai", "--judge-model", "gpt-4o"]
    saves = []
    real_save = arms_run.partial_output

    def counted(runner, config, done):
        saves.append(len(done))
        return real_save(runner, config, done)

    monkeypatch.setattr(arms_run, "partial_output", counted)
    _run(_arms_argv(tmp_path, *judged))

    assert saves == [1, 2, 3, 4]
    assert not (tmp_path / "arms.partial.json").exists()
    saved = json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))

    from dokimi.commands.arms import _parse_arm_specs, run_config_from_args

    args = build_parser().parse_args(_arms_argv(tmp_path, *judged))
    config = run_config_from_args(args)
    prepared = arms_run.prepare_arms(config, _parse_arm_specs(args.arms), QUESTIONS)
    _fake_llm(monkeypatch)
    before = stamp("arms", arms_run.run_prepared(prepared, config, QUESTIONS))
    assert "partial" not in saved and saved["evaluations"]
    assert json.dumps(_normalized(saved), indent=2) == json.dumps(_normalized(before), indent=2)


def test_an_unwritable_out_exits_2_before_any_answer_is_paid_for(tmp_path, monkeypatch, capsys):
    calls = _fake_llm(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    argv = _arms_argv(tmp_path)
    argv[argv.index("--out") + 1] = str(blocker / "arms.json")
    with refusal() as exc:
        _run(argv)
    assert exc.code == 2
    assert calls == []
    assert f"Error: cannot write {blocker / 'arms.json'}" in capsys.readouterr().err


def test_a_judge_failure_names_the_partial_file_it_kept(tmp_path, monkeypatch, capsys):
    _fake_llm(monkeypatch)

    def judge(*a, **k):
        raise ValueError("judge broke")

    monkeypatch.setattr(arms_run, "_build_judge", lambda config: _FakeJudge())
    monkeypatch.setattr(arms_run, "_judge_records", judge)
    with refusal() as exc:
        _run(_arms_argv(tmp_path, "--judge", "--judge-provider", "openai", "--judge-model", "gpt-4o"))
    assert exc.code == 1
    partial = tmp_path / "arms.partial.json"
    assert f"judge broke (4 answered questions are kept in {partial})" in capsys.readouterr().err
    assert json.loads(partial.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 4


@pytest.fixture
def local_skill(tmp_path):
    skill = tmp_path / "local-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: local-skill\ndescription: Local answers\n---\nRead the reference.\n", encoding="utf-8",
    )
    resource = skill / "reference.md"
    resource.write_text("reference text\n", encoding="utf-8")
    return skill


@pytest.mark.parametrize(("flag", "arm"), [
    ("--out", "skill-agent:{skill}"),
    ("--out-md", "skill:{skill}"),
    ("--out", "baseline+skill:{skill}/SKILL.md"),
    ("--out", "skill-catalog:{parent}"),
])
def test_resume_outputs_stay_outside_skill_roots(tmp_path, monkeypatch, local_skill, flag, arm):
    def paid_call(config):
        pytest.fail("The output must be refused before the paid sampling probe")

    monkeypatch.setattr(arms_run, "check_sampling_support", paid_call)
    destination = local_skill / "results" / ("arms.json" if flag == "--out" else "arms.md")
    args = _arms_argv(tmp_path, flag, str(destination), "--plugins", "caveman",
                     arms=arm.format(skill=local_skill, parent=tmp_path))
    with pytest.raises(InputError, match=rf"{flag} .*outside the skill directory"):
        _run(args)
    assert not destination.parent.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("link_inside_skill", [False, True])
def test_resume_refuses_an_output_link_overlapping_a_skill(
    tmp_path, monkeypatch, local_skill, link_inside_skill,
):
    def paid_call(config):
        pytest.fail("The output must be refused before the paid sampling probe")

    monkeypatch.setattr(arms_run, "check_sampling_support", paid_call)
    inside = local_skill / "answers.json"
    outside = tmp_path / "answers.json"
    destination, target = (inside, outside) if link_inside_skill else (outside, inside)
    destination.symlink_to(target)
    args = _arms_argv(tmp_path, "--out", str(destination), arms=f"skill:{local_skill}")
    with pytest.raises(InputError, match=r"--out .*outside the skill directory"):
        _run(args)
    assert not target.exists()


@pytest.fixture
def resumable_skill_run(tmp_path, monkeypatch, local_skill):
    """Keep the regular CLI checkpoint from an interrupted run with read-only skill tools."""
    from dokimi.eval import agent_runner

    calls = _fake_llm(monkeypatch)
    agent_calls = []
    judged = []

    def agent(question, tools, **kwargs):
        agent_calls.append(question)
        return {
            "answer": f"{question}\n{tools[0].call(file='reference.md')}",
            "token_usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "transcript": [],
            "tool_call_count": 1,
            "iterations": 1,
            "stopped_reason": "completed",
        }

    class Judge(_FakeJudge):
        def score_answer(self, library_name, question, answer, context="", ground_truth=None):
            judged.append((question, answer, context))
            return super().score_answer(library_name, question, answer, context, ground_truth)

    monkeypatch.setattr(agent_runner, "run_agent_loop", agent)
    monkeypatch.setattr(arms_run, "_build_judge", lambda config: Judge())
    args = _arms_argv(tmp_path, "--judge", arms=f"baseline,skill-agent:{local_skill}")
    save = _Partial.save

    def interrupt(self, output):
        save(self, output)
        if self.recorded == 2:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(_Partial, "save", interrupt)
        with pytest.raises(SystemExit) as error:
            _run(args)
        assert error.value.code == 1
    checkpoint = tmp_path / "arms.partial.json"
    assert len(calls) == len(agent_calls) == 2
    calls.clear()
    agent_calls.clear()
    return args, checkpoint, local_skill / "reference.md", calls, agent_calls, judged


@pytest.mark.parametrize("defect", [None, "error", "empty"])
def test_resume_uses_complete_answers_in_input_order(resumable_skill_run, tmp_path, defect):
    complete = defect is None
    args, checkpoint, _, calls, agent_calls, judged = resumable_skill_run
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    # A different worker could have answered q1 first. Save only that row.
    saved = payload["answers"][1]
    payload["answers"] = [saved]
    payload["partial"]["questions_recorded"] = 1
    arm = "skill_agent:local-skill"
    if defect == "error":
        saved["arms"][arm]["error"] = "agent failed"
    elif defect == "empty":
        saved["arms"][arm]["answer"] = "  "
    checkpoint.write_text(json.dumps(payload), encoding="utf-8")
    original_bytes = checkpoint.read_bytes()

    _run([*args, "--resume-from", str(checkpoint), "--concurrency", "3"])

    result = load_artifact("arms", tmp_path / "arms.json")
    assert result["resumed_questions"] == int(complete)
    assert [row["question_id"] for row in result["answers"]] == [f"q{i}" for i in range(4)]
    expected = {item["question"] for i, item in enumerate(QUESTIONS) if not complete or i != 1}
    assert set(agent_calls) == expected
    assert len(calls) == len(agent_calls) == len(expected)
    if complete:
        assert result["answers"][1] == saved
    assert all(row["scores"][arm]["judge_context_source"] == "stored" for row in result["evaluations"])
    assert len(judged) == 8
    assert checkpoint.read_bytes() == original_bytes
    assert not (tmp_path / "arms.partial2.json").exists()


@pytest.mark.parametrize("changed, message", [
    ("model", "settings"),
    ("route", "settings"),
    ("commit", "settings"),
    ("question", "questions"),
    ("resource", "treatment contents"),
    ("output", "different path"),
    ("context", "judge context"),
    ("legacy", "no resume fingerprint"),
    ("list", "expected an arms.v1 checkpoint"),
    ("reps", "requires a single run"),
])
def test_resume_refuses_incompatible_checkpoints_before_answers(resumable_skill_run, monkeypatch, changed, message):
    args, checkpoint, resource, calls, agent_calls, _ = resumable_skill_run
    if changed == "model":
        args.extend(["--model", "gpt-4o"])
    if changed == "route":
        monkeypatch.setattr("dokimi.eval.arms_checkpoint.resolve_model", lambda model, provider: "new-route")
    if changed == "commit":
        monkeypatch.setattr("dokimi.eval.arms_checkpoint.dokimi_commit", lambda: "0" * 40, raising=False)
    if changed == "list":
        checkpoint.write_text("[]", encoding="utf-8")
    if changed == "question":
        questions = Path(args[args.index("--questions") + 1])
        questions.write_text(questions.read_text(encoding="utf-8").replace("thing 3", "thing X"), encoding="utf-8")
    if changed == "resource":
        resource.write_text("reference TEXT\n", encoding="utf-8")
    if changed == "output":
        args.extend(["--out-md", str(checkpoint)])
    if changed == "reps":
        args.extend(["--reps", "2"])
    if changed in {"legacy", "context"}:
        payload = json.loads(checkpoint.read_text(encoding="utf-8"))
        if changed == "legacy":
            del payload["partial"]["resume_fingerprint"]
        else:
            payload["judge_materials"].clear()
        checkpoint.write_text(json.dumps(payload), encoding="utf-8")
    before = checkpoint.read_bytes()
    with pytest.raises(InputError, match=message):
        _run([*args, "--resume-from", str(checkpoint)])
    assert calls == agent_calls == []
    assert checkpoint.read_bytes() == before


def test_resume_ignores_skill_git_metadata_and_can_use_another_judge(resumable_skill_run, tmp_path):
    from dokimi.skills import load_skill
    from dokimi.treatments.tools import ViewSkillTool

    args, checkpoint, resource, calls, agent_calls, judged = resumable_skill_run
    metadata = resource.parent / ".git"
    metadata.mkdir()
    (metadata / "index").write_bytes(b"new index")
    (metadata / "internal.md").write_text("not skill content", encoding="utf-8")
    skill = load_skill(resource.parent)
    assert skill.resources == [resource]
    assert "outside the skill directory" in ViewSkillTool(skill).call(file=".git/internal.md")

    _run([*args, "--resume-from", str(checkpoint), "--judge-model", "other-judge", "--correction", "bh"])

    result = load_artifact("arms", tmp_path / "arms.json")
    assert result["resumed_questions"] == 2
    assert len(calls) == len(agent_calls) == 2
    assert len(judged) == 8


def test_resume_refuses_an_edited_profile_before_answers(tmp_path, monkeypatch):
    calls = _fake_llm(monkeypatch)
    profile = tmp_path / "profile.md"
    profile.write_text("Answer briefly.\n", encoding="utf-8")
    args = _arms_argv(tmp_path, arms=f"baseline,profile:{profile}")
    save = _Partial.save

    def interrupt(partial, output):
        save(partial, output)
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(_Partial, "save", interrupt)
        with pytest.raises(SystemExit) as outcome:
            _run(args)
        assert outcome.value.code == 1
    assert len(calls) == 2
    calls.clear()
    profile.write_text("Answer at length.\n", encoding="utf-8")
    checkpoint = tmp_path / "arms.partial.json"
    with pytest.raises(InputError, match="treatment contents differ"):
        _run([*args, "--resume-from", str(checkpoint)])
    assert calls == []


def test_a_matrix_cell_keeps_its_partial_file_until_its_save(tmp_path, monkeypatch, capsys):
    calls = _fake_llm(monkeypatch)
    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({"cells": [
        {"name": "c1", "model": "m", "provider": "openai", "harness": "arms-runner"},
        {"name": "c2", "model": "m", "provider": "openai", "harness": "arms-runner"},
    ]}), encoding="utf-8")
    real_record = arm_runner_mod.question_record

    def record(library_name, q, qid, *a, **k):
        if len(calls) > 10:  # c2's second question: c1 is saved whole, c2 has one question
            raise RuntimeError("boom")
        return real_record(library_name, q, qid, *a, **k)

    monkeypatch.setattr(arm_runner_mod, "question_record", record)
    out_dir = tmp_path / "out"
    with pytest.raises(RuntimeError, match="boom"):
        _run(["arms", "matrix-run", "--product", "onedal", "--questions", str(_questions(tmp_path)),
              "--arm", ARMS, "--matrix-cells", str(cells), "--concurrency", "1",
              "--out-dir", str(out_dir)])

    names = sorted(p.name for p in (out_dir / "cells").iterdir())
    assert names == ["c1.json", "c1.md", "c2.partial.json"]
    data = json.loads((out_dir / "cells" / "c2.partial.json").read_text(encoding="utf-8"))
    assert data["partial"] == {"questions_requested": 4, "questions_recorded": 1}
    assert data["matrix_cell"] == "c2"


def test_a_partial_file_that_cannot_be_written_stops_the_run_with_one_message(tmp_path, monkeypatch, capsys):
    # Three questions are in flight when the first save fails: none after them is asked, and the
    # two that finish after the failure add no second message.
    import threading

    from dokimi import artifacts

    in_flight = threading.Barrier(3, timeout=10)
    calls = []

    def fake(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        in_flight.wait()
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def save(kind, data, path, **kw):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    monkeypatch.setattr(artifacts, "save_artifact", save)
    argv = _arms_argv(tmp_path)
    argv[argv.index("--arm") + 1] = "baseline"
    argv[argv.index("--concurrency") + 1] = "3"
    with refusal() as exc:
        _run(argv)
    assert exc.code == 2
    assert len(calls) == 3
    assert capsys.readouterr().err.count(f"Error: cannot write {tmp_path / 'arms.partial.json'}") == 1


class _RetrievalArm(Treatment):
    """Context that differs per question, as a docs arm retrieves it."""

    name = "docs"
    arm_kind = "docs"

    def prepare(self, question_text, library_name, library_id=None) -> AgentConfig:
        return AgentConfig(injected_context=[{"content": f"doc about {question_text}", "source": "d"}])


def test_a_partial_save_leaves_the_run_records_as_they_were(monkeypatch):
    # Without ids both questions share the judge-context key, so after the second the material is
    # ambiguous and cited for neither; a partial save after the first must not leave it cited.
    from dokimi.eval.arms_run import ArmsRunConfig, PreparedArms

    questions = [{"question": "How do I do a?"}, {"question": "How do I do b?"}]
    config = ArmsRunConfig(product="p", concurrency=1)
    outputs = []
    for on_partial in (None, lambda out: None):
        _fake_llm(monkeypatch)
        runner = arm_runner_mod.ArmRunner([BaselineTreatment(), _RetrievalArm()])
        outputs.append(arms_run.run_prepared(PreparedArms(runner, None, None), config, questions, on_partial))
    without, with_saves = (_normalized(out) for out in outputs)
    assert all("judge_context_sha256" not in rec["arms"]["docs"] for rec in without["answers"])
    assert with_saves == without


def test_a_failure_before_the_first_question_is_done_names_no_partial_file(tmp_path, monkeypatch, capsys):
    _fake_llm(monkeypatch)

    def record(*a, **k):
        raise ValueError("bad record")

    monkeypatch.setattr(arm_runner_mod, "question_record", record)
    with refusal() as exc:
        _run(_arms_argv(tmp_path))
    assert exc.code == 1
    err = capsys.readouterr().err
    assert "Error running arms: bad record" in err and "kept in" not in err
    assert not (tmp_path / "arms.partial.json").exists()


def test_a_stopped_matrix_cell_is_saved_whole_and_its_message_names_no_partial_file(tmp_path, monkeypatch, capsys):
    # A usage limit (run-wide) on the third call: the cell is saved with its `terminated` block and
    # the matrix stops; the partial file is gone, so the message does not point at it.
    from dokimi import llm_cli

    calls = []

    def fake(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        if len(calls) == 3:
            raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({"cells": [{"name": "c1", "model": "m", "provider": "openai",
                                            "harness": "arms-runner"}]}), encoding="utf-8")
    out_dir = tmp_path / "out"
    with refusal() as exc:
        _run(["arms", "matrix-run", "--product", "onedal", "--questions", str(_questions(tmp_path)),
              "--arm", ARMS, "--matrix-cells", str(cells), "--concurrency", "1", "--out-dir", str(out_dir)])
    assert exc.code == 1
    err = capsys.readouterr().err
    assert "Error running matrix cell 'c1': usage limit exceeded" in err and "kept in" not in err
    assert sorted(p.name for p in (out_dir / "cells").iterdir()) == ["c1.json", "c1.md"]
    assert json.loads((out_dir / "cells" / "c1.json").read_text(encoding="utf-8"))["terminated"]["questions_recorded"] == 2


def test_a_run_that_kept_nothing_leaves_an_earlier_runs_partial_file_alone(tmp_path, monkeypatch):
    # An empty question set saves no partial file, so the one an earlier, killed run left is its own.
    _fake_llm(monkeypatch)
    earlier = tmp_path / "arms.partial.json"
    earlier.write_text('{"partial": {"questions_requested": 9, "questions_recorded": 3}}', encoding="utf-8")
    argv = _arms_argv(tmp_path)
    empty = tmp_path / "empty.json"
    empty.write_text("[]", encoding="utf-8")
    argv[argv.index("--questions") + 1] = str(empty)
    _run(argv)
    assert json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))["answers"] == []
    assert json.loads(earlier.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 3


def test_a_cell_named_like_another_cells_partial_file_keeps_its_finished_output(tmp_path, monkeypatch):
    # Cell `x.partial` finishes cells/x.partial.json before cell `x` runs: x's partial file is
    # named when x first saves, so it passes over that finished file instead of replacing it.
    _fake_llm(monkeypatch)
    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({"cells": [
        {"name": name, "model": "m", "provider": "openai", "harness": "arms-runner"} for name in ("x.partial", "x")
    ]}), encoding="utf-8")
    out_dir = tmp_path / "out"
    _run(["arms", "matrix-run", "--product", "onedal", "--questions", str(_questions(tmp_path)),
          "--arm", ARMS, "--matrix-cells", str(cells), "--concurrency", "1", "--out-dir", str(out_dir)])

    cells_dir = out_dir / "cells"
    assert sorted(p.name for p in cells_dir.iterdir()) == ["x.json", "x.md", "x.partial.json", "x.partial.md"]
    finished = json.loads((cells_dir / "x.partial.json").read_text(encoding="utf-8"))
    assert finished["matrix_cell"] == "x.partial" and "partial" not in finished
    assert len(finished["answers"]) == len(QUESTIONS)


def test_a_failed_final_save_names_the_partial_file_with_every_answer(tmp_path, monkeypatch, capsys):
    # --out is a directory: every question is answered and kept, then the whole run's save fails.
    _fake_llm(monkeypatch)
    out = tmp_path / "arms.json"
    out.mkdir()
    with refusal() as exc:
        _run(_arms_argv(tmp_path))
    assert exc.code == 2
    partial = tmp_path / "arms.partial.json"
    err = capsys.readouterr().err
    assert f"Error: cannot write {out}" in err
    assert f"(4 answered questions are kept in {partial})" in err
    assert json.loads(partial.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 4


def test_a_novelty_stop_record_is_not_refused_as_an_arms_partial_file():
    # novelty/analyze_partial.py writes its own `partial` block; records.read reads it as before.
    stop = {"schema_version": "novelty.v1",
            "partial": {"reason": "spend_cap", "stage": "measurement", "message": "m"}}
    assert len(records.read(stop, section="evaluations", required=False)) == 0


def test_a_partial_file_that_cannot_be_removed_only_warns(tmp_path, monkeypatch, capsys):
    # The run is saved whole, so a partial file that cannot be removed is a warning, not a failure.
    _fake_llm(monkeypatch)
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name == "arms.partial.json":
            raise PermissionError(13, "denied", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    _run(_arms_argv(tmp_path))
    assert "partial" not in json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))
    assert (tmp_path / "arms.md").exists()
    assert f"Warning: could not remove {tmp_path / 'arms.partial.json'}" in capsys.readouterr().err
    assert (tmp_path / "arms.partial.json").exists()


def test_a_run_wide_stop_halts_the_other_questions_before_its_partial_save(monkeypatch):
    # q1's usage limit is saved while q2 is between its arms: q2 must see the stop at its next arm,
    # not after the save returns. The save waits until q2 has made that check.
    import threading

    from dokimi import llm_cli
    from dokimi.eval import arm_stop

    stopping, q2_checked, q2_asked = threading.Event(), threading.Event(), threading.Event()
    q2: dict = {"thread": None, "checks": 0, "calls": 0}
    real_halt = arm_stop.halt_if_stopped

    def fake(prompt, model, provider="openai", **kw):
        if "first" in prompt:  # once q2 is in its first arm, so it is between its arms when the stop lands
            assert q2_asked.wait(10)
            raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
        q2["calls"] += 1
        q2_asked.set()
        assert stopping.wait(10)
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def halt(stop):
        if threading.current_thread() is q2["thread"]:
            q2["checks"] += 1
        try:
            real_halt(stop)
        finally:
            if q2["checks"] == 2:
                q2_checked.set()

    def record(done):
        if runner.stop_error is not None:
            stopping.set()
            assert q2_checked.wait(10)

    real_answer = arm_runner_mod.ArmRunner._answer_question

    def answer(self, library_name, library_id, q, stop=None):
        if q["id"] == "q2":
            q2["thread"] = threading.current_thread()
        return real_answer(self, library_name, library_id, q, stop)

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    monkeypatch.setattr(arm_runner_mod, "halt_if_stopped", halt)
    monkeypatch.setattr(arm_runner_mod.ArmRunner, "_answer_question", answer)
    runner = arm_runner_mod.ArmRunner([BaselineTreatment(), BaselineTreatment(name="other")])
    questions = [{"id": "q1", "question": "the first"}, {"id": "q2", "question": "the second"}]
    records = runner.run("lib", questions, concurrency=2, on_record=record)

    assert q2["calls"] == 1  # q2's second arm is never asked
    assert records[1]["arms"]["other"]["error"].startswith("not_asked")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_an_out_symlinked_to_the_partial_name_keeps_the_finished_file(tmp_path, monkeypatch):
    # --out is a dangling link to arms.partial.json: the whole run's save lands there, so the
    # partial file takes the next name and its removal leaves the finished file alone.
    _fake_llm(monkeypatch)
    (tmp_path / "arms.json").symlink_to("arms.partial.json")
    _run(_arms_argv(tmp_path))

    finished = json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))
    assert "partial" not in finished and len(finished["answers"]) == len(QUESTIONS)
    assert not (tmp_path / "arms.partial2.json").exists()


def test_an_arms_partial_block_without_counts_names_no_none():
    message = records.partial_refusal({"schema_version": "arms.v1", "partial": {}}, "out/arms.partial.json")
    assert message is not None and "None" not in message


def test_a_run_never_replaces_the_checkpoint_an_earlier_crashed_run_left(tmp_path, monkeypatch):
    # `--out demo` crashed and left demo.partial.json; a run to `--out demo.json` has the same stem.
    _fake_llm(monkeypatch)
    crashed = tmp_path / "demo.partial.json"
    crashed.write_text('{"partial": {"questions_requested": 9, "questions_recorded": 3}}', encoding="utf-8")
    kept = []
    real = arms_run.run_prepared

    def spy(*args, **kw):
        save = kw["on_partial"]

        def watch(output):
            save(output)
            kept.append(sorted(p.name for p in tmp_path.glob("demo*.partial*.json")))
        kw["on_partial"] = watch
        return real(*args, **kw)

    monkeypatch.setattr(arms_run, "run_prepared", spy)
    argv = _arms_argv(tmp_path)
    argv[argv.index("--out") + 1] = str(tmp_path / "demo.json")
    _run(argv)
    assert json.loads(crashed.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 3
    assert kept and all(names == ["demo.partial.json", "demo.partial2.json"] for names in kept)
    assert sorted(p.name for p in tmp_path.glob("demo*")) == ["demo.json", "demo.partial.json"]


def test_a_failed_save_exits_2_when_another_worker_is_between_arms(monkeypatch):
    import concurrent.futures
    import threading

    saved, q2_in = threading.Event(), threading.Event()

    def fake(prompt, model, provider="openai", **kw):
        if "second" in prompt:
            q2_in.set()
            assert saved.wait(10)
        else:  # q1 finishes only once q2 is in its first arm, so q2 is between its arms at the failed save
            assert q2_in.wait(10)
        return "answer", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    def save(records):
        saved.set()
        raise SystemExit(2)

    def done_first(futures):
        concurrent.futures.wait(futures)
        return iter(list(reversed(futures)))

    from dokimi.eval import arm_stop

    real_halt = arm_stop.halt_if_stopped

    def halt(stop):  # past the failed save, q2's next arm check sees the stop, so it reads the cause
        if saved.is_set():
            stop.wait(10)
        real_halt(stop)

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    monkeypatch.setattr(arm_runner_mod, "as_completed", done_first)
    monkeypatch.setattr(arm_runner_mod, "halt_if_stopped", halt)
    runner = arm_runner_mod.ArmRunner([BaselineTreatment(), BaselineTreatment(name="other")],
                                      model="gpt-4o-mini", provider="openai")
    questions = [{"id": "q1", "question": "the first"}, {"id": "q2", "question": "the second"}]
    with pytest.raises(SystemExit) as exc:
        runner.run("lib", questions, concurrency=2, on_record=save)
    assert exc.value.code == 2


def _bare_partial(recorded: int, answer: str) -> dict:
    return {"arms": ["baseline"], "answers": [{"question_id": "q0", "arms": {"baseline": {"answer": answer}}}],
            "partial": {"questions_requested": 4, "questions_recorded": recorded}}


def test_two_runs_at_once_with_one_stem_keep_their_own_partial_files(tmp_path):
    # `--out demo` and `--out demo.json` both start before either answers: each reserves its file at
    # its first save, so neither replaces nor removes the other's.
    from dokimi.commands.arms import _Partial

    first, second = _Partial(tmp_path / "demo"), _Partial(tmp_path / "demo.json")
    assert first.name() == second.name() == tmp_path / "demo.partial.json"
    first.save(_bare_partial(1, "first-paid-answer"))
    second.save(_bare_partial(1, "second-paid-answer"))
    assert second.name() == tmp_path / "demo.partial2.json"
    second.drop()
    kept = json.loads((tmp_path / "demo.partial.json").read_text(encoding="utf-8"))
    assert kept["answers"][0]["arms"]["baseline"]["answer"] == "first-paid-answer"
    assert not (tmp_path / "demo.partial2.json").exists()


def test_a_name_taken_between_naming_and_reserving_passes_to_the_next(tmp_path, monkeypatch):
    from dokimi.commands import arms as arms_cmd

    taken = tmp_path / "demo.partial.json"
    taken.write_text("{}", encoding="utf-8")  # another run created it after the name was picked
    names = iter([taken])
    real = arms_cmd.fresh_partial_destination
    monkeypatch.setattr(arms_cmd, "fresh_partial_destination", lambda out: next(names, None) or real(out))
    partial = arms_cmd._Partial(tmp_path / "demo.json")
    partial.save(_bare_partial(1, "mine"))
    assert partial.name() == tmp_path / "demo.partial2.json"
    assert taken.read_text(encoding="utf-8") == "{}"


def test_a_run_wide_stop_is_set_while_another_question_holds_the_lock_for_its_save(monkeypatch):
    # q0's partial save holds the lock when q1 hits a usage limit; q2, between its arms, must see
    # the stop at its next arm, not once q0's save is done. The save waits for that check.
    import threading

    from dokimi import llm_cli
    from dokimi.eval import arm_stop

    in_save, q2_asked, q2_checked = threading.Event(), threading.Event(), threading.Event()
    threads: dict = {}
    q2: dict = {"checks": 0, "calls": 0}
    real_halt = arm_stop.halt_if_stopped

    def fake(prompt, model, provider="openai", **kw):
        if "first" in prompt:
            assert in_save.wait(10) and q2_asked.wait(10)
            raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
        if "second" in prompt:
            q2["calls"] += 1
            q2_asked.set()
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def halt(stop):
        mine = threads.get(threading.current_thread()) == "q2"
        second = mine and q2["checks"] == 1
        q2["checks"] += mine
        try:
            if second:
                stop.wait(2)  # set at once with the fix; before it, only after q0's save, which waits for this
            real_halt(stop)
        finally:
            if second:
                q2_checked.set()

    def record(done):
        if [r["question_id"] for r in done] == ["q0"]:
            in_save.set()
            assert q2_checked.wait(10)

    real_answer = arm_runner_mod.ArmRunner._answer_question

    def answer(self, library_name, library_id, q, stop=None):
        threads[threading.current_thread()] = q["id"]
        return real_answer(self, library_name, library_id, q, stop)

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    monkeypatch.setattr(arm_runner_mod, "halt_if_stopped", halt)
    monkeypatch.setattr(arm_runner_mod.ArmRunner, "_answer_question", answer)
    runner = arm_runner_mod.ArmRunner([BaselineTreatment(), BaselineTreatment(name="other")])
    questions = [{"id": "q0", "question": "the zeroth"}, {"id": "q1", "question": "the first"},
                 {"id": "q2", "question": "the second"}]
    records = runner.run("lib", questions, concurrency=3, on_record=record)

    assert q2["calls"] == 1  # q2's second arm is never asked
    assert records[2]["arms"]["other"]["error"].startswith("not_asked")


def test_two_runs_into_a_directory_not_made_yet_reserve_two_names(tmp_path):
    # The default results/arms/ of a fresh checkout: the reservation makes the directory first.
    from dokimi.commands.arms import _Partial

    new = tmp_path / "new"
    first, second = _Partial(new / "demo"), _Partial(new / "demo.json")
    first._reserve()  # both reserve before either has saved, as two runs started at once
    second._reserve()
    assert (first.name().name, second.name().name) == ("demo.partial.json", "demo.partial2.json")


def test_a_failed_first_save_leaves_no_empty_reserved_file(tmp_path, monkeypatch, capsys):
    # The reservation creates the file empty; if the first save then fails, nothing of it stays.
    import errno

    from dokimi import artifacts
    from dokimi.commands.arms import _Partial

    def full(kind, data, path, **kw):
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    monkeypatch.setattr(artifacts, "save_artifact", full)
    partial = _Partial(tmp_path / "demo.json")
    with refusal() as exc:
        partial.save(_bare_partial(1, "lost"))
    assert exc.code == 2
    assert "Error: cannot write" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_reserved_file_that_held_a_save_stays_when_a_later_save_fails(tmp_path, monkeypatch):
    from dokimi import artifacts
    from dokimi.commands.arms import _Partial

    partial = _Partial(tmp_path / "demo.json")
    partial.save(_bare_partial(1, "kept"))

    def full(kind, data, path, **kw):
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(artifacts, "save_artifact", full)
    with refusal():
        partial.save(_bare_partial(2, "lost"))
    kept = json.loads((tmp_path / "demo.partial.json").read_text(encoding="utf-8"))
    assert kept["answers"][0]["arms"]["baseline"]["answer"] == "kept"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_an_out_linked_to_the_partial_name_in_another_case_is_passed_over(tmp_path):
    # On a case-insensitive file system (macOS) ARMS.PARTIAL.JSON is arms.partial.json, so the
    # partial file must not take that name; on Linux the name passed over only costs a number.
    from dokimi.commands.novelty_budget import fresh_partial_destination, partial_destination

    out = tmp_path / "arms.json"
    out.symlink_to("ARMS.PARTIAL.JSON")
    assert fresh_partial_destination(out) == tmp_path / "arms.partial2.json"
    assert partial_destination(out) == tmp_path / "arms.partial2.json"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_an_out_linked_to_the_partial_name_in_another_unicode_form_is_passed_over(tmp_path):
    # APFS and HFS+ also ignore the normalization form: an NFD target of an NFC out is the same file.
    import unicodedata

    from dokimi.commands.novelty_budget import fresh_partial_destination

    out = tmp_path / "café.json"
    out.symlink_to(unicodedata.normalize("NFD", "CAFÉ.PARTIAL.JSON"))
    assert fresh_partial_destination(out) == tmp_path / "café.partial2.json"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_reserved_name_that_is_out_s_own_file_is_given_up(tmp_path, monkeypatch):
    # A folding the name key does not know: here the key is blinded, and the identity check after
    # the exclusive create still sees that out's dangling link now reaches the reserved file.
    from dokimi.commands import arms as arms_cmd
    from dokimi.commands import novelty_budget

    monkeypatch.setattr(novelty_budget, "_resolved", lambda path: str(path))
    out = tmp_path / "arms.json"
    out.symlink_to("arms.partial.json")
    partial = arms_cmd._Partial(out)
    partial.save(_bare_partial(1, "mine"))
    assert partial.name() == tmp_path / "arms.partial2.json"
    assert not (tmp_path / "arms.partial.json").exists() and not out.exists()  # the link dangles again
