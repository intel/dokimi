# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the offline skill workspace progress command through its CLI."""

from __future__ import annotations

import json

import pytest
from cli_inprocess import run_main

from dokimi.commands.skill_create import QUESTIONS, improvement_target

_NAME = "parcelbridge"
_PRIVATE = "workspace private content for redaction"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace with spaces"
    result = run_main(["skill", "init", _NAME, "--out-dir", str(root)], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    return root


def _status(root):
    result = run_main(["skill", "status", _NAME, "--root", str(root), "--json"], cwd=root.parent)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _PRIVATE not in result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document["kind"] == "skill status"
    assert document["cost"]["calls"] == 0
    assert document["verdict"] is None
    return document


def _note(root, field, value):
    path = root / "brief.md"
    text = path.read_text(encoding="utf-8").replace(f"- {field}:\n", f"- {field}: {value}\n")
    path.write_text(text, encoding="utf-8")


def _finish_interview(root, *, confirmed=True, target="skill"):
    if target:
        _note(root, "Improvement target", target)
    for field in QUESTIONS:
        _note(root, field, _PRIVATE)
    if confirmed:
        _note(root, "Owner-confirmed scope and date", "Owner approved 2026-12-18")


def _draft(root):
    path = root / "skills" / _NAME / "SKILL.md"
    path.write_text(
        f"---\nname: {_NAME}\ndescription: Use when retrying a ParcelBridge label purchase.\n---\n"
        "Check the original purchase before changing the request.\n",
        encoding="utf-8",
    )


def _write_evals(root, *, name=_NAME, rows=None):
    if rows is None:
        rows = [{"id": 1, "prompt": _PRIVATE, "expectations": ["Recognizes a timeout as an unknown outcome."]}]
    (root / "evals.json").write_text(json.dumps({"skill_name": name, "evals": rows}), encoding="utf-8")


def _import(root):
    result = run_main(["eval", "import", "evals.json", "--out", "questions.json"], cwd=root)
    assert result.returncode == 0, result.stderr


def test_status_resumes_the_next_unanswered_field_without_echoing_answers(workspace):
    first, second, *_ = QUESTIONS
    _note(workspace, first, _PRIVATE)
    result = _status(workspace)
    data = result["data"]
    assert data["stage"] == "interview"
    assert data["field"] == second and data["question"] == QUESTIONS[second]
    assert len(data["blockers"]) == len(QUESTIONS) - 1
    assert result["next"][0]["argv"] == [
        "dokimi", "skill", "create", _NAME, "--resume-from", str(workspace / "brief.md"), "--json"
    ]
    assert result["artifacts"]["skill"] == str(workspace / "skills" / _NAME / "SKILL.md")
    assert not (workspace / "questions.json").exists()


@pytest.mark.parametrize("decision", [
    "Pending owner approval", "Not confirmed", "TBD", "Declined", "TODO", "no", "None.", "-", "?", "Not yet",
    "To be confirmed", "TBC", "awaiting Dana", "Approved sometime in June", "2026-02-30",
    "Awaiting Dana on 2026-12-18",
])
def test_status_stays_at_confirmation_for_a_pending_or_declined_decision(workspace, decision):
    _finish_interview(workspace, confirmed=False)
    _note(workspace, "Owner-confirmed scope and date", decision)
    assert _status(workspace)["data"]["stage"] == "confirm_scope"


def test_status_requires_owner_confirmation_a_real_draft_and_evals(workspace):
    _finish_interview(workspace, confirmed=False)
    assert _status(workspace)["data"]["stage"] == "confirm_scope"
    _note(workspace, "Owner-confirmed scope and date", "2026-12-18")
    result = _status(workspace)
    assert result["data"]["stage"] == "draft_skill"
    assert result["data"]["blockers"][0]["code"] == "skill_is_draft"
    _draft(workspace)
    result = _status(workspace)
    assert result["data"]["stage"] == "author_evals"
    assert result["data"]["blockers"][0]["code"] == "evals_empty"


def test_status_does_not_split_an_interview_answer_at_a_unicode_separator(workspace):
    _finish_interview(workspace)
    brief = workspace / "brief.md"
    text = brief.read_text(encoding="utf-8")
    brief.write_text(text.replace(_PRIVATE, f"{_PRIVATE}\u2028- Improvement target: cli", 1), encoding="utf-8")

    assert _status(workspace)["data"]["stage"] == "draft_skill"


@pytest.mark.parametrize(
    ("rows", "name", "code"),
    [
        ([{"id": _PRIVATE, "prompt": "task", "expectations": [{}]}], _NAME, "evals_invalid"),
        ([{"id": 1, "prompt": _PRIVATE}], _NAME, "evals_skipped_rows"),
        (None, "other-skill", "evals_skill_mismatch"),
    ],
)
def test_status_reports_unusable_evals_without_echoing_content(workspace, rows, name, code):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace, name=name, rows=rows)
    result = _status(workspace)
    assert result["data"]["stage"] == "author_evals"
    assert result["data"]["blockers"][0]["code"] == code


def test_status_detects_stale_questions_by_content(workspace):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    status = _status(workspace)
    assert status["data"]["stage"] == "import_questions"
    assert status["data"]["blockers"][0]["code"] == "questions_missing"
    # docs/faq.md lists the readiness command before importing or piloting.
    readiness = ["dokimi", "skill", "status", _NAME, "--root", str(workspace), "--readiness"]
    assert status["next"][0]["argv"] == readiness
    assert status["next"][1]["argv"][:3] == ["dokimi", "eval", "import"]
    _import(workspace)
    status = _status(workspace)
    assert status["data"]["stage"] == "local_checks"
    assert [step["argv"][1:3] for step in status["next"]] == [
        ["skill", "status"], ["skill", "check"], ["eval", "leak"], ["skill", "pilot"]
    ]
    _write_evals(workspace, rows=[{"id": 1, "prompt": _PRIVATE, "expectations": ["Explains how to escalate."]}])
    status = _status(workspace)
    assert status["data"]["blockers"][0]["code"] == "questions_stale"
    (workspace / "questions.json").write_text('{"questions":{}}', encoding="utf-8")
    assert _status(workspace)["data"]["blockers"][0]["code"] == "questions_invalid"


_SCORED = json.dumps({"evaluations": [{"id": "1", "scores": {"baseline": {"score": 1}}}]})


@pytest.mark.parametrize(("relative", "key"), [
    ("results/pilot/reference-scored.arms.v1.json", "pilot_reference"),
    ("results/pilot-reference.json", "pilot_reference"),
])
def test_saved_pilot_prompts_review_without_assuming_an_outcome(workspace, relative, key):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    _import(workspace)
    pilot = workspace / relative
    pilot.parent.mkdir(parents=True)
    pilot.write_text(_SCORED, encoding="utf-8")
    result = _status(workspace)
    assert result["data"]["stage"] == "review_pilot"
    assert result["artifacts"][key] == str(pilot)
    assert "Verify the tested revision" in result["data"]["next_step"]
    plain = run_main(["skill", "status", _NAME, "--root", str(workspace)], cwd=workspace.parent)
    assert plain.returncode == 0
    assert "review_pilot" in plain.stdout and str(pilot) in plain.stdout
    assert _PRIVATE not in plain.stdout + plain.stderr


@pytest.mark.parametrize(("relative", "key", "content"), [
    ("results/pilot/pilot.md", "pilot_report", _PRIVATE),
    ("results/pilot/arms/arms.v1.json", "pilot", "{}"),
    ("results/pilot/arms.v1.json", "pilot", _PRIVATE),
    ("results/pilot/reference-scored.arms.v1.json", "pilot_reference", "{}"),
    ("results/pilot/reference-scored.arms.v1.json", "pilot_reference",
     json.dumps({"evaluations": [{"id": "1", "scores": {"baseline": {"error": "judge failed"}}}]})),
    ("results/pilot-reference.json", "pilot_reference",
     json.dumps({"answers": [{"id": "1", "answers": {"baseline": _PRIVATE}}]})),
])
def test_unscored_pilot_is_a_blocker_not_a_review(workspace, relative, key, content):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    _import(workspace)
    pilot = workspace / relative
    pilot.parent.mkdir(parents=True)
    pilot.write_text(content, encoding="utf-8")
    result = _status(workspace)
    assert result["data"]["stage"] == "local_checks"
    assert [b["code"] for b in result["data"]["blockers"]] == ["pilot_unscored"]
    assert result["data"]["next_step"].startswith("Check local readiness,")
    assert result["artifacts"][key] == str(pilot)
    assert result["next"][-1]["argv"][1:3] == ["skill", "pilot"]


def test_status_refuses_non_workspace_directory(tmp_path):
    result = run_main(["skill", "status", _NAME, "--root", "missing", "--json"], cwd=tmp_path)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "input"


def test_readiness_refuses_non_workspace_directory(tmp_path):
    # docs/faq.md keeps exit 1 for readiness blockers; a mistyped --root is an input error.
    result = run_main(["skill", "status", _NAME, "--root", "missing", "--readiness"], cwd=tmp_path)
    assert result.returncode == 2
    assert "Check --root" in result.stderr


def test_status_does_not_suggest_import_over_a_questions_symlink(workspace):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    target = workspace.parent / "external.json"
    target.write_text(_PRIVATE, encoding="utf-8")
    (workspace / "questions.json").symlink_to(target)
    result = _status(workspace)
    assert result["data"]["blockers"][0]["code"] == "questions_symlink"
    assert result["next"] == []
    assert target.read_text(encoding="utf-8") == _PRIVATE


def test_status_rejects_duplicate_yaml_keys(workspace):
    _finish_interview(workspace)
    _draft(workspace)
    path = workspace / "skills" / _NAME / "SKILL.md"
    text = path.read_text(encoding="utf-8").replace("description:", "description: First\ndescription:")
    path.write_text(text, encoding="utf-8")
    assert _status(workspace)["data"]["blockers"][0]["code"] == "skill_invalid"


def test_status_resume_command_handles_a_leading_dash(workspace):
    folder = workspace.rename(workspace.with_name("-workspace"))
    result = run_main(["skill", "status", _NAME, "--root=-workspace", "--json"], cwd=folder.parent)
    resume = json.loads(result.stdout)["next"][0]["argv"]
    resumed = run_main(resume[1:], cwd=folder.parent)
    assert resumed.returncode == 0
    assert json.loads(resumed.stdout)["data"]["remaining"] == 10


def test_status_compares_upgraded_questions_and_reports_missing_legacy_metadata(workspace):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    _import(workspace)
    path = workspace / "questions.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = "questions.v1"
    question = data["questions"][0]
    question["text"] = question.pop("question")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _status(workspace)["data"]["stage"] == "local_checks"
    question["metadata"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    # The canonical reader drops optional v1 nulls. The imported provenance is now missing.
    assert _status(workspace)["data"]["blockers"][0]["code"] == "questions_stale"
    question["metadata"] = "bad"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _status(workspace)["data"]["blockers"][0]["code"] == "questions_invalid"


@pytest.mark.parametrize(("target", "stage", "commands"), [
    ("cli", "improve_product", ["tools inspect", "tools compare"]),
    ("mcp", "improve_product", ["tools inspect", "tools compare"]),
    ("library", "improve_product", ["eval check", "agent run"]),
    ("docs", "improve_docs", ["release check", "recheck"]),
    ("investigate", "investigate", []),
])
def test_product_decision_precedes_skill_work(workspace, target, stage, commands, fake_llm):
    _finish_interview(workspace, target=target)
    result = _status(workspace)
    assert result["data"]["stage"] == stage
    assert result["data"]["improvement_target"] == target
    if target == "cli":
        assert "CLI help with --cli" in result["data"]["next_step"]
    if target == "mcp":
        assert "MCP tools/list inventory with --mcp" in result["data"]["next_step"]
    assert not result["data"]["blockers"]
    assert [step["argv"] for step in result["next"]] == [
        ["dokimi", *command.split(), "--help"] for command in commands
    ]
    for step in result["next"]:
        assert not step["spends"]
        assert run_main(step["argv"][1:], cwd=workspace).returncode == 0
    check = run_main(["skill", "status", _NAME, "--root", ".", "--readiness"], cwd=workspace)
    assert check.returncode == 1
    assert target in check.stderr and "draft" not in check.stderr and _PRIVATE not in check.stderr
    assert not fake_llm.requests


def test_revisit_product_after_pilot_and_return_for_residual_need(workspace):
    _finish_interview(workspace)
    _draft(workspace)
    _write_evals(workspace)
    _import(workspace)
    pilot = workspace / "results/pilot/reference-scored.arms.v1.json"
    pilot.parent.mkdir(parents=True)
    pilot.write_text(_SCORED, encoding="utf-8")
    assert _status(workspace)["data"]["stage"] == "review_pilot"
    brief = workspace / "brief.md"
    initial = brief.read_text(encoding="utf-8")
    brief.write_text(initial.replace("target: skill", "target: library"), encoding="utf-8")
    assert _status(workspace)["data"]["stage"] == "improve_product"
    brief.write_text(initial, encoding="utf-8")
    assert _status(workspace)["data"]["stage"] == "review_pilot"
    assert pilot.read_text(encoding="utf-8") == _SCORED


def test_choose_target_before_drafting_and_resume_legacy_briefs(workspace):
    _finish_interview(workspace, target=None)
    brief = workspace / "brief.md"
    for line in ("- Improvement target:\n", "## Product baseline"):
        result = _status(workspace)
        assert result["data"]["stage"] == "choose_target"
        assert result["data"]["blockers"][0]["code"] == "target_missing"
        assert not result["next"]
        check = run_main(["skill", "status", _NAME, "--root", ".", "--readiness"], cwd=workspace)
        assert check.returncode == 1 and "Improvement target" in check.stderr
        brief.write_text(brief.read_text(encoding="utf-8").replace(line, ""), encoding="utf-8")
    assert _status(workspace)["data"]["stage"] == "draft_skill"


@pytest.mark.parametrize("example", [
    "```markdown\n- Improvement target: docs\n```",
    "<!--\n- Improvement target: docs\n-->",
])
def test_status_uses_the_target_outside_saved_examples(workspace, example):
    _finish_interview(workspace)
    brief = workspace / "brief.md"
    brief.write_text(brief.read_text(encoding="utf-8") + f"\n\n{example}\n", encoding="utf-8")

    assert _status(workspace)["data"]["stage"] == "draft_skill"


@pytest.mark.parametrize("example", [
    "~~~markdown\n## Product baseline\n~~~",
    "<!--\n## Product baseline\n-->",
])
def test_product_baseline_in_example_does_not_change_legacy_status(workspace, example):
    _finish_interview(workspace, target=None)
    brief = workspace / "brief.md"
    legacy = brief.read_text(encoding="utf-8").replace("- Improvement target:\n", "").replace("## Product baseline", "")
    brief.write_text(legacy + f"\n\n{example}\n", encoding="utf-8")

    assert _status(workspace)["data"]["stage"] == "draft_skill"


@pytest.mark.parametrize("legacy", [False, True])
def test_status_preserves_the_target_after_html_details(workspace, legacy):
    _finish_interview(workspace, target="cli")
    brief = workspace / "brief.md"
    content = brief.read_text(encoding="utf-8")
    if legacy:
        content = content.replace("## Product baseline\n", "")
    details = "<details>\n<summary>Evidence</summary>\nVerified the current command.\n</details>\n"
    brief.write_text(content.replace("- Improvement target:", details + "- Improvement target:"), encoding="utf-8")

    data = _status(workspace)["data"]
    assert data["stage"] == "improve_product"
    assert data["improvement_target"] == "cli"


@pytest.mark.parametrize("value", [_PRIVATE, "cli\n- Improvement target: skill", "skill\n- Improvement target:"])
def test_invalid_target_stops_without_suggesting_a_skill(workspace, value):
    _finish_interview(workspace, target=value)
    status = _status(workspace)
    assert status["data"]["blockers"][0]["code"] == "invalid_target"
    assert not status["next"]
    result = run_main(["skill", "status", _NAME, "--root", ".", "--readiness"], cwd=workspace)
    assert result.returncode == 1 and "Improvement target" in result.stderr
    assert _PRIVATE not in result.stderr


@pytest.mark.parametrize("field", ["- Improvement Target: cli", "- **Improvement target:** cli",
                                    "  - Improvement target: cli", "* Improvement target: cli",
                                    "- *Improvement target:* cli", "- `Improvement target`: cli",
                                    "1. Improvement target: cli"])
def test_malformed_target_field_does_not_choose_the_legacy_skill_path(workspace, field):
    _finish_interview(workspace, target=None)
    brief = workspace / "brief.md"
    legacy = brief.read_text(encoding="utf-8").replace("## Product baseline\n", "")
    brief.write_text(legacy.replace("- Improvement target:", field), encoding="utf-8")

    result = _status(workspace)
    assert result["data"]["blockers"][0]["code"] == "invalid_target"
    assert not result["next"]
    check = run_main(["skill", "status", _NAME, "--root", ".", "--readiness"], cwd=workspace)
    assert check.returncode == 1 and "Improvement target" in check.stderr


def test_product_work_needs_evidence_and_confirmation(workspace):
    assert _status(workspace)["data"]["stage"] == "interview"
    _finish_interview(workspace, confirmed=False, target="cli")
    status = _status(workspace)
    assert status["data"]["stage"] == "confirm_scope"
    assert "without a skill" in status["data"]["next_step"]


def test_blank_target_has_an_explicit_undecided_value():
    assert improvement_target(["- Improvement target:  "]) == ""
    assert improvement_target(["- Improvement target:  Library  "]) == "library"
