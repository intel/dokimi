# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The source-checkout pilot in docs/evaluating-treatments.md#run-a-paired-skill-pilot."""

import json
import shlex
import sys
from pathlib import Path

import pytest

from dokimi import records
from dokimi.cli import parse_args
from dokimi.llm import Reply, prompt_text
from dokimi.llm_cli import CliCallError
from dokimi.metrics.usage import UsageRecord
from dokimi.process import Env, run
from scripts.run_skill_pilot import main

MARKER = "demo_marker()"
EXECUTE = ["--execute", "--max-usd", "1"]


@pytest.fixture
def pilot(tmp_path, demo_skill):
    source = tmp_path / "evals.json"
    source.write_text(json.dumps({
        "skill_name": "demo-skill",
        "evals": [
            {"id": case, "prompt": f"Describe behavior for {case}", "expectations": ["States the required behavior."]}
            for case in ("gain", "loss", "missing", "empty", "disputed", "kept")
        ],
    }), encoding="utf-8")
    questions = tmp_path / "questions.json"
    imported = parse_args(["eval", "import", str(source), "--out", str(questions)])
    imported.func(imported)
    dest = tmp_path / "run"
    argv = ["--skill", str(demo_skill), "--questions", str(questions), "--out-dir", str(dest),
            "--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6"]
    return argv, dest


def _reply(request):
    prompt = prompt_text(request)
    if request.provider == "anthropic":
        if "for disputed" in prompt:
            return "YES"
        starts = prompt.split("\n\nANSWER:\n", 1)[1].startswith("observed behavior\n")
        absent_question = "Is this required point ABSENT" in prompt
        return "YES" if starts != absent_question else "NO"
    candidate = MARKER in prompt
    if prompt.endswith("empty") and candidate:
        return ""
    if prompt.endswith("kept") or (prompt.endswith("gain") and candidate) or (prompt.endswith("loss") and not candidate):
        return "observed behavior"
    return "generic answer"


def test_documented_pilot_command_loads_from_source_without_pythonpath(monkeypatch):
    """Run the pilot command from the guide's source-checkout example."""
    project = Path(__file__).resolve().parents[1]
    guide = (project / "docs" / "evaluating-treatments.md").read_text(encoding="utf-8")
    command = next(line for line in guide.splitlines()
                   if line.startswith("../.venv/bin/python ") and "run_skill_pilot" in line)
    args = shlex.split(command.removesuffix("\\"))[1:]
    assert args == ["-m", "scripts.run_skill_pilot"]
    monkeypatch.delenv("PYTHONPATH", raising=False)
    result = run([sys.executable, *args, "--help"], cwd=project, env=Env.inherit(), timeout=30)
    assert result.ok, result.stderr
    assert "Plan or run the paired skill pilot" in result.stdout
    assert "--max-usd" in result.stdout


def test_offline_plan_counts_both_answers_and_polarities_without_creating_output(pilot, fake_llm, capsys):
    argv, dest = pilot
    assert main(argv) == 0
    assert not fake_llm.requests
    assert not dest.exists()
    printed = capsys.readouterr().out
    assert "Answer requests: 12 for 6 cases on openai/gpt-4.1-mini" in printed
    assert "Reference judge requests: 24 on anthropic/claude-sonnet-4-6" in printed
    assert "Estimated total at local list prices: $" in printed


@pytest.mark.parametrize("extra,route,problem", [
    (["--execute"], [], "requires --max-usd"),
    (["--execute", "--max-usd", "nan"], [], "positive number of USD"),
    (["--execute", "--max-usd", "0.00000001"], [], "exceeds --max-usd"),
    (EXECUTE, ["--judge", "openai/not-a-published-model"], "preflight estimate is unknown"),
    (EXECUTE, ["--model", "not-a-provider/model"], "supported PROVIDER/MODEL route"),
])
def test_paid_run_refuses_before_the_first_call(pilot, fake_llm, capsys, extra, route, problem):
    argv, dest = pilot
    try:
        status = main([*argv, *route, *extra])
    except SystemExit as exc:
        status = exc.code
    assert status == 2
    assert problem in capsys.readouterr().err
    assert not fake_llm.requests
    assert not dest.exists()


def test_run_scores_imported_expectations_and_keeps_both_artifacts(pilot, fake_llm, capsys):
    """The guide promises case-specific recommendations for the paired results."""
    argv, dest = pilot
    fake_llm.respond = _reply
    assert main([*argv, *EXECUTE, "--max-output-tokens", "300"]) == 0
    raw = records.load(dest / "arms" / "arms.v1.json")
    scored = records.load(dest / "reference-scored.arms.v1.json")
    assert not raw.judged and scored.judged
    assert (dest / "questions.json").is_file()
    assert [r.key for r in scored] == ["gain", "loss", "missing", "empty", "disputed", "kept"]
    gen = [r for r in fake_llm.requests if r.provider == "openai"]
    check = [r for r in fake_llm.requests if r.provider == "anthropic"]
    assert len(gen) == 12 and len(check) == 22
    assert {r.max_tokens for r in gen} == {300}
    assert sum(MARKER in prompt_text(r) for r in gen) == 6
    assert all(MARKER not in prompt_text(r) for r in check)
    assert sum("Is this required point ABSENT" in prompt_text(r) for r in check) == 11
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "1 gained, 1 lost, 1 still missing, 1 kept, 2 unresolved" in report
    assert "| Fail | Unmeasured | Unresolved |" in report
    assert "| Disputed | Disputed | Unresolved |" in report
    assert "empty_reply" in report
    assert "**Recover missing evidence** for `empty`" in report
    assert "**Review judge disagreements** for `disputed`" in report
    assert "**Investigate losses** for `loss`" in report
    assert "**Address unmet needs** for `missing`" in report
    assert "**Preserve gains** for `gain`" in report
    assert "**Keep passing controls** for `kept`" in report
    assert "rerun the same development cases with the same model routes" in report
    assert "`DOKIMI_RESPONSE_CACHE` unset if the decision depends on variation" in report
    assert "Review any losses or unresolved checks that could change the decision before using the holdout" in report
    assert "freeze the candidate and settings" in report
    assert "run the leak check, and run a holdout pilot" in report
    assert "Reserve new holdout cases if these results inform another edit" in report
    assert main([*argv, *EXECUTE]) == 2
    assert "Choose a fresh directory" in capsys.readouterr().err
    assert len(fake_llm.requests) == 34


def test_truncated_answers_cannot_create_a_gain_or_loss(pilot, fake_llm):
    """The guide calls checks on truncated answers unmeasured."""
    argv, dest = pilot

    def respond(request):
        prompt = prompt_text(request)
        candidate = MARKER in prompt
        if request.provider == "openai" and (prompt.endswith("loss") if candidate else prompt.endswith("gain")):
            return Reply("generic answer", UsageRecord(), finish_reason="length")
        return _reply(request)

    fake_llm.respond = respond
    assert main([*argv, *EXECUTE]) == 0
    scored = {r.key: r for r in records.load(dest / "reference-scored.arms.v1.json")}
    assert scored["gain"].scores["baseline"].aggregate == 0
    assert scored["loss"].scores["skill:demo-skill"].aggregate == 0
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "0 gained, 0 lost, 1 still missing, 1 kept, 4 unresolved" in report
    assert "Baseline — `Output limit reached`" in report
    assert "Candidate — `Output limit reached`" in report
    assert "| Unmeasured | Pass | Unresolved |" in report
    assert "| Pass | Unmeasured | Unresolved |" in report
    assert "**Recover missing evidence** for `gain`, `loss`, `empty`" in report
    assert "raise `--max-output-tokens` for both arms" in report
    assert "**Investigate losses**" not in report
    assert "**Preserve gains**" not in report


def test_errored_grade_does_not_yield_comparisons_from_partial_checks(pilot, fake_llm):
    """The guide calls checks on errored grades unmeasured."""
    argv, dest = pilot
    questions = Path(argv[3])
    data = json.loads(questions.read_text(encoding="utf-8"))
    loss = next(q for q in data["questions"] if q["id"] == "loss")
    loss["grading"]["checks"].insert(0, {"type": "match", "value": "observed behavior"})
    questions.write_text(json.dumps(data), encoding="utf-8")

    def respond(request):
        prompt = prompt_text(request)
        if request.provider == "anthropic" and "for loss" in prompt and "generic answer" in prompt:
            return CliCallError("test judge failed", retryable=False)
        return _reply(request)

    fake_llm.respond = respond
    assert main([*argv, *EXECUTE]) == 0
    loss_record = next(r for r in records.load(dest / "reference-scored.arms.v1.json") if r.key == "loss")
    grade = loss_record.scores["skill:demo-skill"]
    assert grade.error and "test judge failed" in grade.error
    assert grade.raw["checks"][0]["passed"] is False
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "1 gained, 0 lost, 1 still missing, 1 kept, 4 unresolved" in report
    assert "| `match ['observed behavior']` | Pass | Unmeasured | Unresolved |" in report
    assert "test judge failed" in report
    assert "**Recover missing evidence** for `loss`, `empty`" in report


def test_stopped_answering_saves_report_without_starting_the_judge(pilot, fake_llm):
    argv, dest = pilot
    fake_llm.respond = lambda _: CliCallError("test run stopped", retryable=False, run_wide=True)
    with pytest.raises(SystemExit) as caught:
        main([*argv, *EXECUTE])
    assert caught.value.code == 1
    assert fake_llm.requests and all(r.provider == "openai" for r in fake_llm.requests)
    assert not (dest / "reference-scored.arms.v1.json").exists()
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "6 unresolved" in report
    assert "Answer generation stopped before reference scoring." in report
    assert "test run stopped" in report
    assert "**Recover missing evidence**" in report
    assert "Fix call failures before retrying" in report
    assert "**Preserve gains**" not in report


@pytest.mark.parametrize("edit,error", [
    ("missing questions", "--questions"),
    ("empty questions", "contains no cases"),
    ("ungraded questions", "must have answer grading checks"),
    ("skill file", "must be a directory containing SKILL.md"),
    ("output inside skill", "must be outside the skill directory"),
    ("missing skill", "No SKILL.md"),
])
def test_bad_inputs_are_refused_in_the_plan(pilot, fake_llm, capsys, tmp_path, demo_skill, edit, error):
    argv, dest = pilot
    questions = tmp_path / "questions.json"
    if edit == "missing questions":
        questions.unlink()
    elif edit == "empty questions":
        questions.write_text('{"questions": []}', encoding="utf-8")
    elif edit == "ungraded questions":
        questions.write_text('{"questions":[{"id":"none","question":"No expectations"}]}', encoding="utf-8")
    elif edit == "skill file":
        argv += ["--skill", str(demo_skill / "SKILL.md")]
    elif edit == "output inside skill":
        argv += ["--out-dir", str(demo_skill / "results")]
    else:
        (demo_skill / "SKILL.md").unlink()
    assert main(argv) == 2
    assert error in capsys.readouterr().err
    assert not fake_llm.requests
    assert not dest.exists()
