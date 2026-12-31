# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the authoring handoff from docs/start/create-skill.md using the bundled example."""

from __future__ import annotations

import io
import json
import runpy
import shutil
import sys
from pathlib import Path

from cli_inprocess import run_main

from dokimi import records
from dokimi.eval.checklist import ASK_COVERED
from dokimi.llm import prompt_text
from scripts import compare_skill_pilots

BUNDLE = Path(__file__).resolve().parents[1] / "data/skills/design-agent-evals"
NAME = "dokimi-answer-import"
ANSWERS = {
    "Intended users and recurring task": "Reuse skill-creator cases in Dokimi for a baseline comparison.",
    "Observable success and current failure": "Check that the importer keeps every prompt and individual check.",
    "Product and owner": "Dokimi answer import, evaluation team.",
    "Supported versions, environments, and prerequisites": "Source checkout at 0573ad6e2 with local Python.",
    "Boundary or failure": "Use an executable task when grading requires seeing a chart file.",
    "Out-of-scope work and stop conditions": "Leave simple JSON pretty-printing to the user.",
    "Tool, workspace, publishing, and model-provider permissions": "Local synthetic data only. No provider calls.",
    "Sensitive inputs and approved substitutes": "Replace private tickets with synthetic cases.",
    "Evidence to verify": "Read docs/answer-formats.md at 0573ad6e2 and the Python 3.11 json.tool docs.",
    "Release blockers, target improvement, and acceptable cost": "No lost checks or false file claims. Zero spend.",
}


def _reply(request):
    text = prompt_text(request)
    if request.provider == "openai":
        if "Reuse skill-creator evals for an answer comparison" in text or "one-line JSON file" in text:
            return "checked"
        return "missing"
    present = "\n\nANSWER:\nchecked\n" in text
    return "YES" if (ASK_COVERED in text) == present else "NO"


def _status(workspace):
    result = run_main(["skill", "status", NAME, "--root", ".", "--json"], cwd=workspace)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)["data"]["stage"]


def _interview(tmp_path, monkeypatch):
    first, *remaining = ANSWERS.values()
    monkeypatch.setattr(sys, "stdin", io.StringIO(first + "\n\n"))
    result = run_main(["skill", "create", NAME], cwd=tmp_path)
    assert result.returncode == 0 and "Paused" in result.stdout
    workspace = tmp_path / f"{NAME}-workspace"
    brief = workspace / "brief.md"
    assert first in brief.read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(remaining) + "\n"))
    result = run_main(["skill", "create", NAME, "--resume-from", str(brief)], cwd=tmp_path)
    assert result.returncode == 0 and "AUTHORING.md" in result.stdout
    interview = brief.read_text(encoding="utf-8")
    assert f"# Product skill brief for {NAME}" in interview
    for field, answer in ANSWERS.items():
        assert f"- {field}: {answer}" in interview.splitlines()
    assert _status(workspace) == "confirm_scope"
    return workspace, interview


def _confirm_scope(workspace, interview, example):
    brief = workspace / "brief.md"
    confirmation = "- Owner-confirmed scope and date:"
    scope, blank, _ = interview.partition(confirmation + "\n")
    assert blank
    scope = scope.replace("- Improvement target:\n", "- Improvement target: skill\n")
    handoff = example.split(confirmation)[1].split("## Example `skills/")[0]
    approval, state, tables = handoff.replace("### ", "## ").partition("- Current state and next question:")
    assert state
    brief.write_text(scope + blank + state + tables, encoding="utf-8")
    assert _status(workspace) == "confirm_scope"
    brief.write_text(scope + confirmation + approval + state + tables, encoding="utf-8")
    assert _status(workspace) == "import_questions"
    verified = brief.read_text(encoding="utf-8")
    assert verified.startswith(scope)
    assert all(answer in verified for answer in ANSWERS.values())
    return verified


def test_interview_to_paired_dev_report(tmp_path, monkeypatch, fake_llm, capsys):
    workspace, interview = _interview(tmp_path, monkeypatch)
    installed = tmp_path / "agent-profile" / "skills" / BUNDLE.name
    shutil.copytree(BUNDLE, installed)
    assert not (workspace / "cli.py").exists()
    doc = installed / "references/product-skill-example.md"
    example = doc.read_text(encoding="utf-8")
    skill = workspace / "skills" / NAME
    brief = workspace / "brief.md"
    (skill / "SKILL.md").write_text(example.split("```markdown\n")[1].split("```", 1)[0], encoding="utf-8")
    draft = workspace / "reviewed.json"
    monkeypatch.chdir(workspace)
    runpy.run_path(str(installed / "scripts/export_answer_cases.py"))["main"](
        [str(doc), "--skill-name", NAME, "--out", str(draft)])
    assert json.loads((workspace / "evals.json").read_text(encoding="utf-8"))["evals"] == []
    draft.replace(workspace / "evals.json")
    verified = _confirm_scope(workspace, interview, example)
    for args in (["skill", "check", "--root", ".", NAME, "--strict"],
                 ["eval", "import", "evals.json", "--format", "skill-creator-evals", "--out", "questions.json"],
                 ["eval", "leak", str(skill), "questions.json"]):
        result = run_main(args, cwd=workspace)
        assert result.returncode == 0, (result.stdout, result.stderr)
    out = workspace / "results" / "pilot"
    assert _status(workspace) == "local_checks"
    argv = ["skill", "pilot", "--skill", str(skill), "--questions", str(workspace / "questions.json"),
            "--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6", "--out-dir", str(out)]
    assert run_main(argv, cwd=workspace).returncode == 0
    assert not fake_llm.requests and not out.exists()
    fake_llm.respond = _reply
    execute = ["--execute", "--max-usd", "1"]
    result = run_main([*argv, *execute], cwd=workspace)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _status(workspace) == "review_pilot"
    assert [r.key for r in records.load(out / "reference-scored.arms.v1.json")] == ["1", "2", "3"]
    report = (out / "pilot.md").read_text(encoding="utf-8")
    assert "4 gained" in report and "2 kept" in report and "0 unresolved" in report
    assert sum(r.provider == "openai" for r in fake_llm.requests) == 6
    assert sum(r.provider == "anthropic" for r in fake_llm.requests) == 24
    assert brief.read_text(encoding="utf-8") == verified
    revised = out.with_name("revised")
    candidate = skill / "SKILL.md"
    candidate.write_text(candidate.read_text(encoding="utf-8") + "\nCheck every case ID.\n", encoding="utf-8")
    result = run_main([*argv[:-1], str(revised), *execute], cwd=workspace)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert compare_skill_pilots.main([str(out), str(revised)]) == 0
    assert "## Next decision" in capsys.readouterr().out
