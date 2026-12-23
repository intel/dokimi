# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The source-checkout pilot in docs/evaluating-treatments.md#run-a-paired-skill-pilot."""

import errno
import json
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import artifacts, llm, records
from dokimi.cli import main as cli_main
from dokimi.cli import parse_args
from dokimi.commands import skill_pilot_run
from dokimi.digest import digest_text
from dokimi.eval.arm_runner import CONTEXT_PROMPT_PREFIX
from dokimi.llm import Reply, prompt_text
from dokimi.llm_cli import CliCallError
from dokimi.metrics.usage import UsageRecord
from dokimi.process import Env, run
from dokimi.skills.loader import load_skill
from scripts.run_skill_pilot import main

MARKER = "demo_marker()"
EXECUTE = ["--execute", "--max-usd", "1"]


def _import_pilot(tmp_path, demo_skill, source):
    questions = tmp_path / "questions.json"
    imported = parse_args(["eval", "import", str(source), "--out", str(questions)])
    imported.func(imported)
    dest = tmp_path / "run"
    argv = ["--skill", str(demo_skill), "--questions", str(questions), "--out-dir", str(dest),
            "--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6"]
    return argv, dest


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
    return _import_pilot(tmp_path, demo_skill, source)


@pytest.fixture
def promptfoo_pilot(tmp_path, demo_skill, fake_llm):
    source = tmp_path / "promptfooconfig.json"
    source.write_text(json.dumps({
        "prompts": ["What is the answer?"],
        "providers": ["openai:gpt-4.1-mini"],
        "tests": [
            {"assert": [{"type": "contains", "value": "forbidden"}]},
            {"assert": [{"type": "not-contains", "value": "forbidden"}]},
            {"assert": [{"type": "not-icontains-all", "value": ["FORBIDDEN", "VALUE"], "weight": 0}]},
        ],
    }), encoding="utf-8")
    fake_llm.respond = lambda request: "candidate answer" if MARKER in prompt_text(request) else "forbidden value"
    return _import_pilot(tmp_path, demo_skill, source)


def _set_first_negate(argv, negate):
    questions = Path(argv[3])
    data = json.loads(questions.read_text(encoding="utf-8"))
    data["questions"][0]["grading"]["checks"][0]["negate"] = negate
    questions.write_text(json.dumps(data), encoding="utf-8")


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
                   if line.startswith("../.venv/bin/python ") and "skill pilot" in line)
    args = shlex.split(command.removesuffix("\\"))[1:]
    assert args == ["cli.py", "skill", "pilot"]
    monkeypatch.delenv("PYTHONPATH", raising=False)
    # Wheel CI sets this to keep the checkout off the installed package import path.
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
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
        status: str | int | None = main([*argv, *route, *extra])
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


def test_paid_run_sends_the_answer_prompts_it_prices(promptfoo_pilot, fake_llm, monkeypatch):
    """The paired pilot guide's estimate prices the prompts sent by both arms."""
    argv, _ = promptfoo_pilot
    questions = Path(argv[3])
    data = json.loads(questions.read_text(encoding="utf-8"))
    del data["questions"][0]["prompt_style"]
    questions.write_text(json.dumps(data), encoding="utf-8")
    priced = []
    price = skill_pilot_run._price

    def record_price(prompts, model, provider, reply_tokens, *, answer_tokens=0):
        if provider == "openai":
            priced.extend(prompts)
        return price(prompts, model, provider, reply_tokens, answer_tokens=answer_tokens)

    monkeypatch.setattr(skill_pilot_run, "_price", record_price)
    assert main([*argv, *EXECUTE]) == 0
    sent = [prompt_text(request) for request in fake_llm.requests if request.provider == "openai"]
    assert len(sent) == 6
    assert sorted(priced) == sorted(sent)


def test_paid_run_uses_the_skill_revision_it_priced(promptfoo_pilot, fake_llm, demo_skill, monkeypatch, capsys):
    """The paired pilot guide prices and reports the snapshot used in the answers."""
    argv, dest = promptfoo_pilot
    source = demo_skill / "SKILL.md"
    original = source.read_text(encoding="utf-8").replace("name: demo-skill\n", "")
    source.write_bytes(("\ufeff" + original.replace("\n", "\r\n")).encode("utf-8"))
    resource = demo_skill / "patterns" / "simd.md"
    resource.parent.mkdir()
    resource.write_text("# SIMD patterns", encoding="utf-8")
    original_skill = load_skill(demo_skill)
    assert "patterns/simd.md" in original_skill.resource_manifest()
    expected_context = original_skill.as_context()
    assert main(argv) == 0
    estimate_label = "Estimated total at local list prices: $"
    estimate = capsys.readouterr().out.split(estimate_label, 1)[1].splitlines()[0]
    price_limit = str(float(estimate) + 0.0001)
    save_questions = skill_pilot_run.save_questions_artifact

    def save_after_skill_edit(data, path):
        updated = original.replace("---\n", "---\nname: revised-skill\n", 1).replace(MARKER, "revised_marker()")
        source.write_text(updated + " New instructions." * 500, encoding="utf-8")
        return save_questions(data, path)

    monkeypatch.setattr(skill_pilot_run, "save_questions_artifact", save_after_skill_edit)
    assert main([*argv, "--execute", "--max-usd", price_limit]) == 0
    prompts = [prompt_text(request) for request in fake_llm.requests]
    expected_prompt = CONTEXT_PROMPT_PREFIX.format(context=expected_context) + "What is the answer?"
    assert prompts.count(expected_prompt) == 3
    assert prompts.count("What is the answer?") == 3
    assert "revised_marker()" in source.read_text(encoding="utf-8")
    digest = digest_text(expected_context)
    raw = records.load(dest / "arms" / "arms.v1.json")
    assert raw.conditions == ("baseline", "skill:demo-skill")
    assert all(r.answers["skill:demo-skill"].raw["metadata"]["skill_context_sha256"] == digest for r in raw)
    materials = json.loads((dest / "arms" / "arms.v1.json").read_text(encoding="utf-8"))["judge_materials"]
    assert materials and all("patterns/simd.md" not in material for material in materials.values())
    snapshot = Path(raw.records[0].answers["skill:demo-skill"].raw["metadata"]["skill_path"])
    assert not snapshot.exists()
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "The candidate's saved judge context omits the bundled-file inventory." in report
    assert estimate_label + estimate in report
    assert f"Injected skill digest: {digest}" in report
    assert f"Skill directory: {demo_skill.resolve()}" in report
    assert main([*argv, "--out-dir", str(dest.with_name("repriced")), "--max-usd", price_limit]) == 2
    assert "exceeds --max-usd" in capsys.readouterr().err
    assert len(fake_llm.requests) == 6


def test_report_distinguishes_opposite_expectations(promptfoo_pilot):
    """The paired pilot guide reports the condition graded for each paired result."""
    argv, dest = promptfoo_pilot
    _set_first_negate(argv, False)
    assert main([*argv, *EXECUTE]) == 0
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    label = "match any of ['forbidden'] (anywhere, case-sensitive, literal punctuation, preserve whitespace)"
    assert f"| `{label}` | Pass | Fail | Lost |" in report
    assert f"| `not ({label})` | Fail | Pass | Gained |" in report


def test_zero_weight_check_keeps_its_individual_verdicts(promptfoo_pilot):
    """The guide reports completed zero-weight checks independently of the aggregate."""
    argv, dest = promptfoo_pilot
    assert main([*argv, *EXECUTE]) == 0
    scored = records.load(dest / "reference-scored.arms.v1.json")
    zero = next(r for r in scored if r.key == "2")
    assert zero.scores["baseline"].aggregate is None
    assert zero.scores["skill:demo-skill"].aggregate is None
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "2 gained, 1 lost, 0 still missing, 0 kept, 0 unresolved" in report
    assert "Recover missing evidence" not in report
    case = report.split("### Case `2`", maxsplit=1)[1]
    assert "Baseline — `Unscored`" in case and "Candidate — `Unscored`" in case
    assert ("| `not (match all of ['FORBIDDEN', 'VALUE'] (anywhere, literal punctuation, preserve whitespace)) "
            "(weight 0)` | Fail | Pass | Gained |") in case


@pytest.mark.parametrize("negate", ["false", None, 0, 1.5, [], {}])
def test_paid_run_rejects_non_boolean_negate_before_calls(promptfoo_pilot, fake_llm, capsys, negate):
    """The paired pilot guide requires a Boolean negate when the field is present."""
    argv, dest = promptfoo_pilot
    _set_first_negate(argv, negate)
    assert main([*argv, *EXECUTE]) == 2
    assert "question '0', check 0: negate must be a Boolean" in capsys.readouterr().err
    assert not fake_llm.requests
    assert not dest.exists()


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
    assert "| `match any of ['observed behavior'] (at the end)` | Pass | Unmeasured | Unresolved |" in report
    assert "test judge failed" in report
    assert "**Recover missing evidence** for `loss`, `empty`" in report


@pytest.mark.parametrize("json_output", [False, True])
def test_pilot_with_no_successful_grades_exits_one_and_keeps_paid_evidence(
    pilot, fake_llm, capsys, monkeypatch, json_output,
):
    argv, dest = pilot

    def respond(request):
        if request.provider == "anthropic":
            return CliCallError("test judge failed", retryable=False)
        return _reply(request)

    fake_llm.respond = respond
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, *EXECUTE,
                                     *(["--json"] if json_output else [])])
    with pytest.raises(SystemExit) as stopped:
        cli_main()
    assert stopped.value.code == 1
    output = capsys.readouterr()
    assert "eval score reference" in output.err
    assert (dest / "arms/arms.v1.json").is_file()
    assert (dest / "reference-scored.arms.v1.json").is_file()
    assert (dest / "pilot.md").is_file()
    if json_output:
        doc = json.loads(output.out)
        assert doc["status"] == "partial"
        assert doc["artifacts"]["report"] == str(dest / "pilot.md")
        assert "No pilot grades succeeded" in doc["reason"]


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


def test_report_names_the_scope_of_json_assertions(tmp_path, demo_skill, fake_llm):
    """The pilot's expectation column identifies the check that changed."""
    source = tmp_path / "promptfooconfig.json"
    source.write_text(json.dumps({
        "prompts": ["Return an object."],
        "providers": ["openai:gpt-4.1-mini"],
        "tests": [{"assert": [{"type": "is-json"}, {"type": "contains-json"}]}],
    }), encoding="utf-8")
    argv, dest = _import_pilot(tmp_path, demo_skill, source)
    fake_llm.respond = lambda r: 'Result: {"ok":true}' if MARKER in prompt_text(r) else '{"ok":true}'
    assert main([*argv, *EXECUTE]) == 0
    report = (dest / "pilot.md").read_text(encoding="utf-8")
    assert "| `whole answer is JSON` | Pass | Fail | Lost |" in report
    assert "| `contains a JSON object or array` | Pass | Pass | Kept |" in report


@pytest.mark.parametrize("extra,status,exit_code", [
    ([], "complete", None),
    (["--execute"], "failed", 2),
    (["--execute", "--max-usd", "0.00000001"], "budget_stopped", 3),
])
def test_cli_json_preflight_is_offline(pilot, fake_llm, capsys, monkeypatch, extra, status, exit_code):
    argv, dest = pilot
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *extra])
    if exit_code is None:
        cli_main()
    else:
        with pytest.raises(SystemExit) as stopped:
            cli_main()
        assert stopped.value.code == exit_code

    doc = json.loads(capsys.readouterr().out)
    assert doc["schema_version"] == "cli_output.v1"
    assert doc["kind"] == "skill pilot"
    assert doc["status"] == status
    assert doc["cost"]["calls"] == 0
    if status == "complete":
        assert doc["data"]["mode"] == "plan"
        assert doc["data"]["answer_requests"] == 12
        assert doc["data"]["judge_requests"] == 24
        assert doc["data"]["estimated_usd"] > 0
    assert not fake_llm.requests
    assert not dest.exists()


def test_cli_json_paid_run_names_saved_evidence(pilot, fake_llm, capsys, monkeypatch):
    argv, dest = pilot
    fake_llm.respond = _reply
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    cli_main()

    doc = json.loads(capsys.readouterr().out)
    assert doc["kind"] == "skill pilot"
    assert doc["status"] == "complete"
    assert doc["data"]["mode"] == "execute"
    assert Path(doc["artifacts"]["questions"]) == dest / "questions.json"
    assert Path(doc["artifacts"]["report"]) == dest / "pilot.md"
    assert all(Path(path).is_file() for path in doc["artifacts"].values())
    assert len(fake_llm.requests) == 34
    assert doc["cost"]["calls"] == 34
    assert doc["cost"]["spent_usd"] == 0.034
    assert doc["cost"]["priced"] is True
    assert doc["cost"]["cap_usd"] is None



@pytest.mark.parametrize("report_fails", [False, True])
def test_cli_json_stopped_run_names_partial_evidence(pilot, fake_llm, capsys, monkeypatch, caplog, report_fails):
    argv, dest = pilot
    if report_fails:
        def write_report(path, *_args, **_kwargs):
            raise OSError(errno.ENOSPC, "test disk full", path)

        monkeypatch.setattr(skill_pilot_run, "write_text_atomic", write_report)
    fake_llm.respond = lambda _: CliCallError("test run stopped", retryable=False, run_wide=True)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    with pytest.raises(SystemExit) as stopped:
        cli_main()
    assert stopped.value.code == 1

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "partial"
    if report_fails:
        assert "report" not in doc["artifacts"]
        assert "Could not write the stopped pilot report" in caplog.text
    else:
        assert Path(doc["artifacts"]["report"]) == dest / "pilot.md"
    assert Path(doc["artifacts"]["answers"]) == dest / "arms" / "arms.v1.json"
    assert "scored" not in doc["artifacts"]
    assert all(Path(path).is_file() for path in doc["artifacts"].values())
    assert fake_llm.requests and all(r.provider == "openai" for r in fake_llm.requests)

    assert doc["cost"]["calls"] == len(fake_llm.requests)
    assert doc["cost"]["priced"] is False


def test_cli_json_failed_answers_save_identifies_the_checkpoint(pilot, fake_llm, capsys, monkeypatch):
    from dokimi.eval import arm_runner

    argv, dest = pilot
    answers = dest / "arms" / "arms.v1.json"
    save = arm_runner.save_artifact

    def fail_final(kind, payload, path):
        if path == answers:
            raise OSError(errno.ENOSPC, "test disk full", path)
        return save(kind, payload, path)

    monkeypatch.setattr(arm_runner, "save_artifact", fail_final)
    fake_llm.respond = _reply
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    with pytest.raises(SystemExit) as stopped:
        cli_main()
    assert stopped.value.code == 2
    doc = json.loads(capsys.readouterr().out)
    assert doc["cost"]["calls"] == len(fake_llm.requests) == 12
    assert doc["cost"]["spent_usd"] == 0.012
    assert not answers.exists()
    checkpoint = dest / "arms" / "arms.v1.partial.json"
    assert json.loads(checkpoint.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 6
    assert doc["artifacts"] == {"questions": str(dest / "questions.json"), "partial_answers": str(checkpoint)}


@pytest.mark.parametrize("failed_output", ["scored", "report"])
def test_cli_json_paid_write_failure_keeps_saved_evidence(
    pilot, fake_llm, capsys, monkeypatch, failed_output,
):
    """The pilot evidence named in docs/evaluating-treatments.md must reflect what was saved."""
    argv, dest = pilot
    scored = dest / "reference-scored.arms.v1.json"
    save_artifact = artifacts.save_artifact

    def save(kind, payload, path):
        if path == scored:
            raise OSError(errno.ENOSPC, "test disk full", path)
        return save_artifact(kind, payload, path)

    def write_report(path, *_args, **_kwargs):
        raise OSError(errno.ENOSPC, "test disk full", path)

    if failed_output == "scored":
        monkeypatch.setattr(artifacts, "save_artifact", save)
    else:
        monkeypatch.setattr(skill_pilot_run, "write_text_atomic", write_report)
    fake_llm.respond = _reply
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    with pytest.raises(SystemExit) as stopped:
        cli_main()
    assert stopped.value.code == 2

    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert doc["status"] == "failed"
    assert doc["error"]["code"] == "input"
    assert "test disk full" in doc["error"]["message"]
    assert doc["cost"]["calls"] == len(fake_llm.requests) == 34
    assert doc["cost"]["spent_usd"] == 0.034
    expected = {"questions": dest / "questions.json", "answers": dest / "arms" / "arms.v1.json"}
    if failed_output == "report":
        expected["scored"] = scored
    assert doc["artifacts"] == {key: str(path) for key, path in expected.items()}
    assert all(path.is_file() for path in expected.values())
    assert not (dest / "pilot.md").exists()


def test_cli_json_interrupted_judge_preserves_spend_and_answers(pilot, fake_llm, capsys, monkeypatch):
    argv, dest = pilot

    def interrupt_judge(request):
        if request.provider == "anthropic":
            raise KeyboardInterrupt
        return _reply(request)

    fake_llm.respond = interrupt_judge
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    with pytest.raises(KeyboardInterrupt):
        cli_main()

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "partial"
    assert "interrupted" in doc["reason"]
    assert doc["cost"]["calls"] == len(fake_llm.requests) > 12
    assert doc["cost"]["spent_usd"] == 0.012
    assert doc["cost"]["priced"] is False  # The judge request never returned its usage.
    assert doc["artifacts"] == {
        "questions": str(dest / "questions.json"), "answers": str(dest / "arms" / "arms.v1.json"),
    }
    assert all(Path(path).is_file() for path in doc["artifacts"].values())


def test_cli_json_paid_score_exit_keeps_saved_evidence(pilot, fake_llm, capsys, monkeypatch):
    from dokimi.commands import answer_formats

    argv, dest = pilot
    score = answer_formats.cmd_eval_reference

    def score_then_exit(args):
        score(args)
        raise SystemExit(5)

    monkeypatch.setattr(answer_formats, "cmd_eval_reference", score_then_exit)
    fake_llm.respond = _reply
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    with pytest.raises(SystemExit) as stopped:
        cli_main()
    assert stopped.value.code == 5

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "failed"
    assert doc["error"]["code"] == "infra"
    assert doc["cost"]["calls"] == len(fake_llm.requests) == 34
    assert doc["cost"]["spent_usd"] == 0.034
    assert set(doc["artifacts"]) == {"questions", "answers", "scored"}
    assert Path(doc["artifacts"]["scored"]) == dest / "reference-scored.arms.v1.json"
    assert all(Path(path).is_file() for path in doc["artifacts"].values())


def test_cli_json_cost_counts_transport_retry_and_excludes_response_cache_hits(
    promptfoo_pilot, fake_llm, capsys, monkeypatch, tmp_path,
):
    argv, _ = promptfoo_pilot
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _: None))
    fake_llm.usage = UsageRecord(cost_usd=0.001)
    fake_llm.push(CliCallError("transient test failure", retryable=True))
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    cli_main()

    first = json.loads(capsys.readouterr().out)
    calls = len(fake_llm.requests)
    assert first["status"] == "complete"
    assert first["cost"]["calls"] == calls
    assert first["cost"]["spent_usd"] == pytest.approx((calls - 1) * 0.001)
    assert first["cost"]["priced"] is False

    argv[argv.index("--out-dir") + 1] = str(tmp_path / "replay")
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", "pilot", *argv, "--json", *EXECUTE])
    cli_main()

    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "complete"
    assert len(fake_llm.requests) == calls
    assert replay["cost"]["calls"] == replay["cost"]["spent_usd"] == 0
