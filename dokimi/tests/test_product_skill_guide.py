# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the product skill walkthrough from the published inputs to per-check verdicts."""

from __future__ import annotations

import io
import json
import re
import shlex
import sys
from pathlib import Path

import pytest

from cli_inprocess import run_main

from dokimi.artifacts import load_artifact
from dokimi.eval.checklist import ASK_COVERED
from dokimi.llm import prompt_text

GUIDE = Path(__file__).resolve().parents[1] / "docs/start/create-skill.md"


def _commands(guide: str) -> list[list[str]]:
    return [shlex.split(line)[1:] for line in guide.splitlines() if line.startswith("dokimi ")]


def _run(command: list[str], cwd: Path) -> None:
    result = run_main(command, cwd=cwd)
    assert result.returncode == 0, (command, result.stdout, result.stderr)


def _reply(request):
    if request.provider == "openai":
        return "Example response"
    prompt = prompt_text(request)
    if "Required point:" in prompt:
        return "YES" if ASK_COVERED in prompt else "NO"
    return json.dumps(dict.fromkeys(
        ["correctness", "completeness", "specificity", "code_quality", "actionability", "aggregate"], 80))


@pytest.mark.parametrize("route", ["human", "agent"])
def test_product_skill_walkthrough(tmp_path, monkeypatch, fake_llm, route):
    """Follow docs/start/create-skill.md §§1–6 from an empty directory to per-criterion results."""
    guide = GUIDE.read_text(encoding="utf-8")
    create, init, *steps = _commands(guide)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    _run(create if route == "human" else init, tmp_path)
    workspace = tmp_path / "parcelbridge-workspace"
    if route == "agent":
        steps = _commands((workspace / "AUTHORING.md").read_text(encoding="utf-8"))
    check, convert, leak, compare = steps
    for lang, path in [("markdown", "skills/parcelbridge/SKILL.md"), ("json", "evals.json")]:
        block, = re.findall(rf"^```{lang}\n(.*?)^```", guide, re.MULTILINE | re.DOTALL)
        (workspace / path).write_text(block, encoding="utf-8")
    for command in (check, convert, leak, compare):
        _run(command, workspace)
    assert not fake_llm.requests
    questions = load_artifact("questions", workspace / "questions.json")["questions"]
    assert [q["id"] for q in questions] == ["1", "2", "3"]
    criteria = [c["criterion"] for q in questions for c in q["grading"]["checks"]]
    assert len(criteria) == 6

    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "offline")
    fake_llm.respond = _reply
    _run([*compare, "--execute", "--max-usd", "1.00"], workspace)
    answers = [prompt_text(r) for r in fake_llm.requests if r.provider == "openai"]
    assert len(answers) == 6
    assert all(sum(q["question"] in p for p in answers) == 2 for q in questions)
    assert all(c not in p for c in criteria for p in answers)
    assert sum("A timeout leaves the outcome of a purchase uncertain." in p for p in answers) == 3
    run_dir = workspace / compare[compare.index("--out-dir") + 1]
    assert (run_dir / "pilot.md").is_file()

    prompts = [prompt_text(r) for r in fake_llm.requests if r.provider == "anthropic"]
    assert all(sum(c in p for p in prompts) == 4 for c in criteria)
    scored = load_artifact("arms", run_dir / "reference-scored.arms.v1.json")
    assert len(scored["evaluations"]) == 3
    for row in scored["evaluations"]:
        assert set(row["scores"]) == {"baseline", "skill:parcelbridge"}
        for verdict in row["scores"].values():
            assert verdict["passed"] is True and len(verdict["checks"]) == 2
