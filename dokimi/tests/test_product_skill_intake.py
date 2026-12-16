# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Offline handoff in the bundled eval-design skill's product-skill-intake.md."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.questions.artifact import load_questions

BUNDLE = Path(__file__).resolve().parents[1] / "data/skills/dokimi-design-evals"
CHECK = BUNDLE / "scripts/check_answer_cases.py"


def _check(path: Path, *args: str) -> None:
    runpy.run_path(str(CHECK))["main"]([str(path), *args])


def _cli(*args: str) -> None:
    parsed = build_parser().parse_args(list(args))
    parsed.func(parsed)


def _write(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _case(case_id: int = 10, prompt: str = "How should I verify that both checks survived import?") -> dict:
    return {
        "id": case_id,
        "prompt": prompt,
        "expected_output": "Steps to compare the imported criteria to the original expectations.",
        "expectations": ["Identifies where to inspect the question's independent criteria after import."],
        "files": [],
    }


def _set(*rows: object, name: str = "dokimi-answer-import") -> dict:
    return {"skill_name": name, "evals": list(rows)}


def _assert_imported(source: Path, dest: Path) -> None:
    """The documented handoff keeps all case IDs, the actual prompts, and explicit checks."""
    cases = json.loads(source.read_text(encoding="utf-8"))
    loaded = load_questions(dest)
    assert loaded.source_version == "questions.v2"
    questions = loaded.artifact["questions"]
    assert len(questions) == len(cases["evals"])
    for question, row in zip(questions, cases["evals"], strict=True):
        assert question["id"] == str(row["id"])
        assert question["question"] == row["prompt"]
        assert question["expected_skill"] == cases["skill_name"]
        assert question["metadata"]["expected_output"] == row["expected_output"]
        assert question["metadata"].get("files", []) == row["files"]
        checks = question["grading"]["checks"]
        assert [(check["type"], check["criterion"]) for check in checks] == [
            ("judge", criterion) for criterion in row["expectations"]
        ]


def test_worked_example_and_independent_case_use_real_offline_handoff(tmp_path, capsys):
    """Check and hand off: the worked example can be copied, checked, and imported."""
    example = (BUNDLE / "references/product-skill-example.md").read_text(encoding="utf-8")
    skill = tmp_path / "skills" / "dokimi-answer-import"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(example.split("```markdown\n")[1].split("```", 1)[0], encoding="utf-8")
    dev = tmp_path / "evals.json"
    dev.write_text(example.split("```json\n")[1].split("```", 1)[0], encoding="utf-8")
    reviewer = tmp_path / "reviewer"
    reviewer.mkdir()
    reserved = _write(reviewer / "evals.json", _set(_case(
        prompt="The report says Dokimi skipped a row, and my output IDs are strings instead of numbers. "
               "How do I find the missing case before I compare answers?",
    ) | {"expected_output": "An explanation of how to reconcile native and imported case IDs.",
         "expectations": ["Shows how to compare the IDs as strings to identify a missing native case."],
         "files": ["original-case-notes.json"]}))
    reserved_text = reserved.read_bytes()
    dev_text = dev.read_bytes()

    _check(dev)
    assert "for dokimi-answer-import (3 total)" in capsys.readouterr().out
    _check(reserved, "--against", str(dev))
    assert "for dokimi-answer-import (1 total)" in capsys.readouterr().out
    assert reserved.read_bytes() == reserved_text
    assert dev.read_bytes() == dev_text
    _cli("skill", "check", "--root", str(tmp_path), "dokimi-answer-import", "--strict")

    for source in (dev, reserved):
        questions = source.with_name("questions.json")
        _cli("eval", "import", str(source), "--format", "skill-creator-evals", "--out", str(questions))
        _assert_imported(source, questions)
        _cli("eval", "leak", str(skill), str(questions))


@pytest.mark.parametrize(
    ("data", "diagnostic"),
    [
        (None, "skill_name must be nonblank text"),
        (_set(_case(), name=" "), "skill_name must be nonblank text"),
        ({"skill_name": "dokimi-answer-import", "evals": {}}, "evals must be a nonempty list"),
        (_set(), "evals must be a nonempty list"),
        (_set(None), "row 1 must be an object with an integer id"),
        (_set(_case() | {"id": "10"}), "row 1 must be an object with an integer id"),
        (_set(_case() | {"id": True}), "row 1 must be an object with an integer id"),
        (_set(_case() | {"prompt": " \n"}), "eval 10: prompt must be nonblank text"),
        (_set(_case() | {"expected_output": None}), "eval 10: expected_output must be nonblank text"),
        (_set(_case() | {"expectations": "text"}), "eval 10: expectations must be a list"),
        (_set(_case() | {"expectations": [None]}), "eval 10: expectations must be a list"),
        (_set(_case() | {"expectations": []}), "eval 10: expectations must contain at least one check"),
        (_set(_case() | {"files": [""]}), "eval 10: files must be a list"),
        (_set(_case(), _case(prompt="A second prompt")), "eval 10: duplicate id"),
        (_set(_case(prompt="A user request"), _case(11, " A USER\nrequest ")), "eval 11: duplicate prompt from eval 10"),
    ],
)
def test_invalid_case_handoff_reports_path_and_defect(tmp_path, capsys, data, diagnostic):
    """Check and hand off: the checker exits 2 for invalid case fields or duplicates."""
    path = _write(tmp_path / "evals.json", data)
    with pytest.raises(SystemExit) as exc:
        _check(path)
    assert exc.value.code == 2
    assert f"{path}: {diagnostic}" in capsys.readouterr().err


@pytest.mark.parametrize("content", [None, b"", b"{", b"\xff"])
def test_unreadable_case_handoff_reports_path(tmp_path, capsys, content):
    """Check and hand off: unreadable or invalid JSON exits 2 with the input path."""
    path = tmp_path / "evals.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(SystemExit) as exc:
        _check(path)
    assert exc.value.code == 2
    assert f"{path}: cannot read evals JSON" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("other", "diagnostic"),
    [
        (_set(_case(11, "Different prompt"), name="another-skill"), "different skill_name values"),
        (_set(_case(prompt="Different prompt")), "shared eval IDs [10]"),
        (_set(_case(11, "  A USER\trequest  ")), "shared prompt in evals 11 and 10"),
    ],
)
def test_reserved_cases_must_be_disjoint_and_for_same_skill(tmp_path, capsys, other, diagnostic):
    """Check and hand off: separate files must name the same skill with disjoint IDs and prompts."""
    dev = _write(tmp_path / "dev.json", _set(_case(prompt="A user request")))
    reserved = _write(tmp_path / "reviewer.json", other)
    with pytest.raises(SystemExit) as exc:
        _check(reserved, "--against", str(dev))
    assert exc.value.code == 2
    assert f"{reserved} and {dev}: {diagnostic}" in capsys.readouterr().err
