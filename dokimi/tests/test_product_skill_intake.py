# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Offline export and import from the bundled eval-design skill's product-skill-intake.md."""

from __future__ import annotations

import json
import re
import runpy
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.commands.skill_create import improvement_target
from dokimi.questions.artifact import load_questions

BUNDLE = Path(__file__).resolve().parents[1] / "data/skills/dokimi-design-evals"
EXPORT = BUNDLE / "scripts/export_answer_cases.py"
NAME = "dokimi-answer-import"


def _export(notes: Path, path: Path, *args: str, name: str = NAME) -> None:
    runpy.run_path(str(EXPORT))["main"]([str(notes), "--skill-name", name, "--out", str(path), *args])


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
    }


def _set(*rows: object, name: str = NAME) -> dict:
    return {"skill_name": name, "evals": list(rows)}


def _notes(path: Path, *rows: object) -> Path:
    path.write_text("# Reviewed cases\n\n" + "\n".join(
        f"```json eval\n{json.dumps(row)}\n```\n" for row in rows
    ), encoding="utf-8")
    return path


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
    """Check and hand off: export the worked notes and import both sets using the documented CLI."""
    example = BUNDLE / "references/product-skill-example.md"
    example_text = example.read_text(encoding="utf-8")
    brief = example_text.split("## Example `brief.md` excerpt", 1)[1].split("## Example `skills/", 1)[0]
    assert "- Improvement target: skill" in brief.splitlines()
    assert improvement_target(brief.replace("- Improvement target: skill\n", "").splitlines()) == ""
    skill = tmp_path / "skills" / NAME
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(example_text.split("```markdown\n")[1].split("```", 1)[0], encoding="utf-8")
    dev = tmp_path / "evals.json"
    _export(example, dev)
    assert f"Exported 3 cases for {NAME} to {dev}" in capsys.readouterr().out
    assert example.read_text(encoding="utf-8") == example_text
    dev_rows = [json.loads(block) | {"files": []} for block in re.findall(r"^```json eval\n(.*?)\n```$", example_text, re.M | re.S)]
    assert len(dev_rows) == 3
    assert json.loads(dev.read_text(encoding="utf-8")) == _set(*dev_rows)

    reviewer = tmp_path / "reviewer"
    reviewer.mkdir()
    reserved_row = _case(prompt=(
        "The report says Dokimi skipped a row, and my output IDs are strings instead of numbers. "
        "How do I find the missing case before I compare answers?"
    )) | {
        "expected_output": "An explanation of how to reconcile native and imported case IDs.",
        "expectations": ["Shows how to compare the IDs as strings to identify a missing native case."],
        "files": ["original-case-notes.json"],
    }
    reserved_notes = _notes(reviewer / "scenarios.md", reserved_row)
    reserved = reviewer / "evals.json"
    dev_bytes = dev.read_bytes()
    _export(reserved_notes, reserved, "--against", str(dev))
    assert f"Exported 1 case for {NAME} to {reserved}" in capsys.readouterr().out
    assert dev.read_bytes() == dev_bytes
    assert json.loads(reserved.read_text(encoding="utf-8")) == _set(reserved_row)

    _cli("skill", "check", "--root", str(tmp_path), NAME, "--strict")
    for source in (dev, reserved):
        questions = source.with_name("questions.json")
        _cli("eval", "import", str(source), "--format", "skill-creator-evals", "--out", str(questions))
        _assert_imported(source, questions)
        _cli("eval", "leak", str(skill), str(questions))


def test_utf8_signature_keeps_the_first_case_fence(tmp_path):
    """Check and hand off requires the complete set of reviewed UTF-8 notes."""
    notes = _notes(tmp_path / "notes.md", *(_case(i, f"Request {i}") for i in range(3)))
    text = notes.read_text(encoding="utf-8").removeprefix("# Reviewed cases\n\n")
    notes.write_text(text, encoding="utf-8-sig")
    target = tmp_path / "evals.json"
    _export(notes, target)
    assert [row["id"] for row in json.loads(target.read_text(encoding="utf-8"))["evals"]] == [0, 1, 2]


def test_export_ignores_other_fences_and_keeps_case_text(tmp_path):
    """Draft the skill and cases: only tagged top-level JSON objects are exported."""
    row = _case(-1, "What should I check?\nI use the operator ≥ and format a .json file.")
    notes = _notes(tmp_path / "scenarios.md", row)
    text = notes.read_text(encoding="utf-8")
    notes.write_text(
        "````markdown\n```JSON eval\n{\n```\n````\n\n"
        "```json evaluation\n{\n```\n\n"
        "<!--\n```json eval\n{\n```\n-->\n\n"
        "    ```json eval\n    {\n    ```\n\n" + text,
        encoding="utf-8",
    )
    path = tmp_path / "evals.json"
    _export(notes, path)
    assert json.loads(path.read_text(encoding="utf-8")) == _set(row | {"files": []})


@pytest.mark.parametrize(("fence", "opening_line", "diagnostic"), [
    ("- Reviewed:\n\n  ```json eval\n  {case}\n  ```\n", 3, "top-level, unindented"),
    ("> ```json eval\n> {case}\n> ```\n", 1, "top-level, unindented"),
    ("  ```json eval\n{case}\n```\n", 1, "top-level, unindented"),
    ("```JSON eval\n{case}\n```\n", 1, "open case fences with ```json eval"),
    ("```json  eval\n{case}\n```\n", 1, "open case fences with ```json eval"),
    ("```json eval extra\n{case}\n```\n", 1, "open case fences with ```json eval"),
    ("````json eval\n{case}\n````\n", 1, "open case fences with ```json eval"),
    ("~~~json eval\n{case}\n~~~\n", 1, "open case fences with ```json eval"),
])
def test_malformed_case_fence_fails_even_with_a_valid_case(tmp_path, capsys, fence, opening_line, diagnostic):
    notes = _notes(tmp_path / "reviewer.md", _case())
    valid = notes.read_text(encoding="utf-8") + "\n"
    notes.write_text(valid + fence.format(case=json.dumps(_case(11, "Another request"))), encoding="utf-8")
    dev = _write(tmp_path / "dev.json", _set(_case(12, "A dev request")))
    target = tmp_path / "evals.json"
    with pytest.raises(SystemExit) as exc:
        _export(notes, target, "--against", str(dev))
    assert exc.value.code == 2
    error = capsys.readouterr().err
    line = len(valid.splitlines()) + opening_line
    assert f"{notes}:{line}:" in error and diagnostic in error
    assert not target.exists()


def test_export_accepts_an_indented_commonmark_closing_fence(tmp_path):
    notes = _notes(tmp_path / "notes.md", _case())
    text = notes.read_text(encoding="utf-8")
    notes.write_text(text.removesuffix("```\n") + "   ````  \n", encoding="utf-8")
    target = tmp_path / "evals.json"
    _export(notes, target)
    assert json.loads(target.read_text(encoding="utf-8")) == _set(_case() | {"files": []})


@pytest.mark.parametrize(
    ("rows", "diagnostic"),
    [
        ([], "provide at least one `json eval` case fence"),
        ([None], "each case must be a JSON object"),
        ([_case() | {"assertions": []}], "unknown case fields ['assertions']"),
        ([_case() | {"id": "10"}], "use a case object with an integer id"),
        ([_case() | {"id": True}], "use a case object with an integer id"),
        ([_case() | {"prompt": " \n"}], "prompt must be nonblank text"),
        ([_case() | {"expected_output": None}], "expected_output must be nonblank text"),
        ([_case() | {"expectations": "text"}], "expectations must be a nonempty list"),
        ([_case() | {"expectations": [None]}], "expectations must be a nonempty list"),
        ([_case() | {"expectations": []}], "expectations must be a nonempty list"),
        ([_case() | {"files": [""]}], "files must be a list"),
        ([_case() | {"files": None}], "files must be a list"),
        ([_case(), _case(prompt="A second prompt")], "duplicate id 10"),
        ([_case(prompt="A user request"), _case(11, " A USER\nrequest ")], "duplicate prompt from eval 10"),
        ([_case(prompt="Ask about \ud800")], "case text must be valid UTF-8"),
    ],
)
def test_invalid_case_notes_fail_before_output(tmp_path, capsys, rows, diagnostic):
    """Check and hand off: invalid cases, duplicate IDs and duplicate prompts exit 2."""
    notes = _notes(tmp_path / "scenarios.md", *rows)
    path = tmp_path / "evals.json"
    with pytest.raises(SystemExit) as exc:
        _export(notes, path)
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert str(notes) in error and diagnostic in error
    assert not path.exists()


@pytest.mark.parametrize(("payload", "diagnostic"), [
    (None, "cannot read UTF-8 input"),
    (b"\xff", "cannot read UTF-8 input"),
    (b"```json eval\n", "unclosed case fence"),
    (b"```json eval\n{}\n    ```", "unclosed case fence"),
    (b"```json eval\n{}\n\t```", "unclosed case fence"),
    (b"```json eval\n{\n```\n", "cannot read JSON"),
    (b'```json eval\n{"id": 10, "id": 11}\n```\n', "duplicate JSON key 'id'"),
])
def test_unreadable_case_notes_fail_before_output(tmp_path, capsys, payload, diagnostic):
    """Check and hand off: invalid files and malformed fences report their input path."""
    notes = tmp_path / "scenarios.md"
    if payload is not None:
        notes.write_bytes(payload)
    path = tmp_path / "evals.json"
    with pytest.raises(SystemExit) as exc:
        _export(notes, path)
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert str(notes) in error and diagnostic in error
    assert not path.exists()


@pytest.mark.parametrize(
    ("other", "diagnostic"),
    [
        (_set(_case(11, "Different prompt"), name="another-skill"), "different skill_name values"),
        (_set(_case(prompt="Different prompt")), "shared eval IDs [10]"),
        (_set(_case(11, "  A USER\trequest  ")), "shared prompt in evals 10 and 11"),
        (_set(), "use a dev set with a nonempty evals list"),
        (_set(_case() | {"id": None}), "use a case object with an integer id"),
    ],
)
def test_reserved_cases_must_be_disjoint_and_for_same_skill(tmp_path, capsys, other, diagnostic):
    """Check and hand off: reviewer export requires a matching skill and disjoint IDs and prompts."""
    dev = _write(tmp_path / "dev.json", other)
    notes = _notes(tmp_path / "reviewer.md", _case(prompt="A user request"))
    reserved = tmp_path / "reviewer.json"
    with pytest.raises(SystemExit) as exc:
        _export(notes, reserved, "--against", str(dev))
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert str(dev) in error and diagnostic in error
    assert not reserved.exists()


def test_export_refuses_to_overwrite_the_workspace_placeholder(tmp_path, capsys):
    """Check and hand off: export to a fresh path before replacing an init placeholder."""
    placeholder = _write(tmp_path / "evals.json", _set())
    old_bytes = placeholder.read_bytes()
    notes = _notes(tmp_path / "scenarios.md", _case())
    with pytest.raises(SystemExit) as exc:
        _export(notes, placeholder)
    assert exc.value.code == 2
    assert f"{placeholder}: already exists" in capsys.readouterr().err
    assert placeholder.read_bytes() == old_bytes
    review_path = tmp_path / "evals.reviewed.json"
    _export(notes, review_path)
    assert json.loads(review_path.read_text(encoding="utf-8")) == _set(_case() | {"files": []})


def test_export_requires_a_nonblank_name_and_an_existing_output_parent(tmp_path, capsys):
    """Check and hand off: export requires a named skill and a fresh path in an existing directory."""
    notes = _notes(tmp_path / "scenarios.md", _case())
    path = tmp_path / "absent" / "evals.json"
    with pytest.raises(SystemExit) as exc:
        _export(notes, path, name=" \n")
    assert exc.value.code == 2
    assert "--skill-name must be nonblank text" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        _export(notes, path)
    assert exc.value.code == 2
    assert f"{path}: cannot write export" in capsys.readouterr().err
    assert not path.parent.exists()


def test_failed_export_write_removes_the_incomplete_output(tmp_path, capsys, monkeypatch):
    """Check and hand off: a failed write exits 2 and the author can retry the export."""
    notes = _notes(tmp_path / "scenarios.md", _case())
    path = tmp_path / "evals.json"
    real_open = Path.open

    @contextmanager
    def fail_export(file, mode="r", *args, **kwargs):
        with real_open(file, mode, *args, **kwargs) as stream:
            yield stream
        if file == path and mode == "xb":
            raise OSError("simulated close failure")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_export)
        with pytest.raises(SystemExit) as exc:
            _export(notes, path)
    assert exc.value.code == 2
    assert f"{path}: cannot write export: simulated close failure" in capsys.readouterr().err
    assert not path.exists()
    _export(notes, path)
    assert json.loads(path.read_text(encoding="utf-8")) == _set(_case() | {"files": []})
