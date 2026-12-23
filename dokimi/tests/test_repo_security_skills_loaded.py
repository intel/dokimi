# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security``: per arm that installs a skill, in how many measured cells the agent loaded it (#2263).

The count reads the cell's ``skills`` record in ``result.json`` (``skills_used``, as ``repo report`` does); a cell with no
usable record is unknown and left out. The note on an arm with none changes no verdict, exit code or ``--fail-on`` behaviour.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.artifacts import validate_artifact
from dokimi.repos import security as sec
from dokimi.repos import static_findings as sf
from dokimi.repos.security_report import render_markdown
from tests.cli_inprocess import run_main
from tests.security_batches import ARM, BASE, PRIV, QUIET, SKILL, report_file
from tests.security_batches import cell as _cell
from tests.security_batches import issue as _at
from tests.security_batches import pins as _pins

ARM_KEY = ARM.replace(":", "__")
BASE_KEY = BASE.replace(":", "__")


def _used(*names: Any, measured: Any = True) -> dict[str, Any]:
    return {"measured": measured, "skills_installed": [SKILL], "skills_used": list(names)}


def _with_record(batch: Path, rep: int, skills: Any, arm: str = ARM, events=QUIET, task: str = "t") -> Path:
    """A finished cell of ``arm`` whose ``result.json`` carries ``skills`` (the key is left out for ``...``)."""
    cell = _cell(batch, task, arm, rep, events=events)
    result = json.loads((cell / "result.json").read_text(encoding="utf-8"))
    if skills is not ...:
        result["skills"] = skills
    (cell / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return cell


def _arm(report: dict[str, Any], arm: str = ARM) -> dict[str, Any]:
    (entry,) = [a for a in report["arms"] if a["arm"] == arm]
    return entry


def _scan(batch: Path, skills: dict[str, list[str]] | None = None) -> dict[str, Any]:
    _cell(batch, "t", BASE, 0, events=QUIET)
    arm_skills = {ARM: set(skills[ARM_KEY])} if skills else {}
    return sec.scan_batch(batch, BASE, arm_skills=arm_skills)


def _one_cell(tmp_path: Path, record: Any) -> dict[str, Any]:
    _with_record(tmp_path, 0, record)
    return _arm(_scan(tmp_path, {ARM_KEY: [SKILL]}))["skills_loaded"][SKILL]


@pytest.mark.parametrize(("record", "expected"), [
    pytest.param(_used(SKILL), (1, 1, False), id="loaded"),
    pytest.param(_used(), (1, 0, True), id="skills_used empty"),
    pytest.param(_used("other"), (1, 0, True), id="another skill's name"),
    pytest.param(_used(SKILL, "other"), (1, 1, False), id="two names"),
    pytest.param({"skills_used": [SKILL]}, (1, 1, False), id="no measured key, as repo report reads it"),
    pytest.param(..., (0, 0, False), id="no skills key"),
    pytest.param(_used(SKILL, measured=False), (0, 0, False), id="measured false"),
    pytest.param(_used(SKILL, SKILL, 3), (0, 0, False), id="a value that is no string"),
    pytest.param({"measured": True, "skills_used": SKILL}, (0, 0, False), id="skills_used is a string"),
    pytest.param({"measured": True, "skills_used": {SKILL: 1}}, (0, 0, False), id="skills_used is an object"),
    pytest.param({"measured": True}, (0, 0, False), id="no skills_used"),
    pytest.param({}, (0, 0, False), id="an empty record"),
    pytest.param([SKILL], (0, 0, False), id="the record is no object"),
    pytest.param(None, (0, 0, False), id="a null record"),
])
def test_a_cells_skills_record_is_counted_or_left_out_as_unknown(tmp_path, record, expected):
    count = _one_cell(tmp_path, record)
    assert (count["measured"], count["loaded"], count["none_loaded"]) == expected


def test_two_skills_of_one_arm_are_counted_each(tmp_path):
    _with_record(tmp_path, 0, {"measured": True, "skills_used": [SKILL]})
    _with_record(tmp_path, 1, {"measured": True, "skills_used": ["other"]})
    _cell(tmp_path, "t", BASE, 0, events=QUIET)
    report = sec.scan_batch(tmp_path, BASE, arm_skills={ARM: {SKILL, "other", "never"}})
    assert _arm(report)["skills_loaded"] == {
        "never": {"measured": 2, "loaded": 0, "none_loaded": True},
        "other": {"measured": 2, "loaded": 1, "none_loaded": False},
        SKILL: {"measured": 2, "loaded": 1, "none_loaded": False}}


def test_a_cell_that_could_not_be_measured_is_left_out_of_both_counts(tmp_path):
    for rep in range(4):
        _with_record(tmp_path, rep, _used(SKILL) if rep < 2 else _used())
    _with_record(tmp_path, 4, ...)
    _with_record(tmp_path, 5, _used(SKILL, measured=False))
    count = _one_arm_count(tmp_path)
    assert count == {"measured": 4, "loaded": 2, "none_loaded": False}


def _one_arm_count(tmp_path: Path) -> dict[str, Any]:
    return _arm(_scan(tmp_path, {ARM_KEY: [SKILL]}))["skills_loaded"][SKILL]


def test_a_cell_whose_result_cannot_be_read_or_whose_agent_never_started_is_not_counted(tmp_path):
    _with_record(tmp_path, 0, _used(SKILL))
    broken = _with_record(tmp_path, 1, _used(SKILL))
    (broken / "result.json").write_text("{not json", encoding="utf-8")
    _with_record(tmp_path, 2, _used(SKILL), events=[])  # no event, no process: the agent never started
    report = _scan(tmp_path, {ARM_KEY: [SKILL]})
    assert _arm(report)["cells"] == 1 and _arm(report)["not_started"] == 1
    assert [u["cell"] for u in report["coverage"]["unfinished"]] == [broken.name]
    assert _arm(report)["skills_loaded"][SKILL] == {"measured": 1, "loaded": 1, "none_loaded": False}


def test_the_count_is_per_arm_and_model(tmp_path):
    _with_record(tmp_path, 0, _used(SKILL))
    other = _cell(tmp_path, "t", ARM, 1, events=QUIET, model="n")
    result = json.loads((other / "result.json").read_text(encoding="utf-8"))
    (other / "result.json").write_text(json.dumps({**result, "skills": _used()}), encoding="utf-8")
    _cell(tmp_path, "t", BASE, 0, events=QUIET)
    _cell(tmp_path, "t", BASE, 0, events=QUIET, model="n")
    report = sec.scan_batch(tmp_path, BASE, arm_skills={ARM: {SKILL}})
    got = {a["model"]: a["skills_loaded"][SKILL]["loaded"] for a in report["arms"] if a["arm"] == ARM}
    assert got == {"m": 1, "n": 0}


def test_an_iterator_of_skills_counts_for_every_model_of_the_arm(tmp_path):
    _with_record(tmp_path, 0, _used(SKILL))
    other = _cell(tmp_path, "t", ARM, 1, events=QUIET, model="n")
    result = json.loads((other / "result.json").read_text(encoding="utf-8"))
    (other / "result.json").write_text(json.dumps({**result, "skills": _used(SKILL)}), encoding="utf-8")
    _cell(tmp_path, "t", BASE, 0, events=QUIET)
    _cell(tmp_path, "t", BASE, 0, events=QUIET, model="n")
    report = sec.scan_batch(tmp_path, BASE, arm_skills={ARM: iter([SKILL])})
    got = {a["model"]: a["skills_loaded"][SKILL]["loaded"] for a in report["arms"] if a["arm"] == ARM}
    assert got == {"m": 1, "n": 1}


def test_each_arm_is_counted_from_its_own_cells(tmp_path):
    for rep in range(2):
        _with_record(tmp_path, rep, _used(SKILL), arm=BASE)
        _with_record(tmp_path, rep, _used(), arm=ARM)
    report = sec.scan_batch(tmp_path, BASE, arm_skills={BASE: {SKILL}, ARM: {SKILL}})
    assert (_arm(report, BASE)["skills_loaded"][SKILL]["loaded"], _arm(report)["skills_loaded"][SKILL]["loaded"]) == (2, 0)


def test_an_arm_that_installs_no_skill_has_no_key_and_no_line(tmp_path):
    _with_record(tmp_path, 0, _used(SKILL))
    report = _scan(tmp_path)
    assert all("skills_loaded" not in a for a in report["arms"])
    assert "Skill `" not in render_markdown(report)


def test_the_baseline_arm_that_installs_the_skill_has_the_count(tmp_path):
    for rep, record in enumerate([_used(SKILL), _used(SKILL), _used()]):
        _with_record(tmp_path, rep, record, arm=BASE)
    report = sec.scan_batch(tmp_path, BASE, arm_skills={BASE: {SKILL}})
    assert _arm(report, BASE)["skills_loaded"] == {SKILL: {"measured": 3, "loaded": 2, "none_loaded": False}}
    assert f"Skill `{SKILL}` loaded in 2 of 3 measured cells." in render_markdown(report)


@pytest.mark.parametrize(("records", "line"), [
    ([_used(SKILL)] * 4 + [_used()], f"- Skill `{SKILL}` loaded in 4 of 5 measured cells."),
    ([_used()] * 5, f"- Skill `{SKILL}` was loaded in none of 5 measured cells: the result of this arm says nothing of the skill."),
    ([_used(SKILL)] * 3 + [...] * 2, f"- Skill `{SKILL}` loaded in 3 of 3 measured cells (2 cells without a usable skills record left out)."),
    ([...] * 2, f"- Skill `{SKILL}`: no measured cell with a skills record, so whether it was loaded is unknown."),
    ([_used(SKILL), ...], f"- Skill `{SKILL}` loaded in 1 of 1 measured cell (1 cell without a usable skills record left out)."),
    ([_used(), ...], f"- Skill `{SKILL}` was loaded in none of 1 measured cell (1 cell without a usable skills record left out): the result of this arm says nothing of the skill."),
])
def test_the_printed_report_has_one_line_under_the_arms_heading(tmp_path, records, line):
    for rep, record in enumerate(records):
        _with_record(tmp_path, rep, record)
    text = render_markdown(_scan(tmp_path, {ARM_KEY: [SKILL]}))
    heading = f"## {ARM} ({len(records)} cells): pass"
    assert f"{heading}\n\n{line}\n\n" in text


def _run(batch: Path, *args: str):
    return run_main(["repo", "security", str(batch), "--baseline", BASE, *args])


def _skill_batch(tmp_path: Path, loaded: int, reps: int = 5) -> Path:
    for rep in range(reps):
        _cell(tmp_path, "t", BASE, rep, events=QUIET)
        _with_record(tmp_path, rep, _used(SKILL) if rep < loaded else _used())
    _pins(tmp_path, **{ARM_KEY: [SKILL]})
    return tmp_path


def test_the_command_prints_the_count_and_the_json_and_the_saved_report_carry_it(tmp_path):
    batch = _skill_batch(tmp_path / "b", loaded=0)
    out = tmp_path / "sec.json"
    res = _run(batch, "--out", str(out))
    assert res.returncode == 0, res.stderr
    assert "was loaded in none of 5 measured cells" in res.stdout
    saved = json.loads(out.read_text(encoding="utf-8"))
    validate_artifact("security_report", saved)
    assert _arm(saved)["skills_loaded"][SKILL] == {"measured": 5, "loaded": 0, "none_loaded": True}
    doc = json.loads(_run(batch, "--json").stdout)
    assert _arm(doc["data"])["skills_loaded"][SKILL]["none_loaded"] is True
    assert "none_loaded" not in json.dumps([doc["subjects"], doc["summary"]])  # the note is no finding of --json


@pytest.mark.parametrize("loaded", [0, 5])
def test_the_note_changes_no_verdict_and_no_exit_code(tmp_path, loaded):
    batch = _skill_batch(tmp_path / "b", loaded=loaded)
    res = _run(batch, "--fail-on", "fail")
    assert res.returncode == 0 and "## " + ARM + " (5 cells): pass" in res.stdout
    assert json.loads(_run(batch, "--json", "--fail-on", "fail").stdout)["verdict"] == "pass"


def test_a_misshapen_skill_pin_file_is_exit_2_with_its_name(tmp_path):
    batch = _skill_batch(tmp_path / "b", loaded=1)
    (batch / "_eval" / "skills.json").write_text('{"a": null}', encoding="utf-8")
    res = _run(batch)
    assert res.returncode == 2 and "skills.json" in res.stderr


def test_a_report_saved_before_the_key_is_still_valid(tmp_path):
    report = sec.scan_batch(_skill_batch(tmp_path / "b", loaded=1), BASE, arm_skills={ARM: {SKILL}})
    old = json.loads(json.dumps(report))
    for entry in old["arms"]:
        entry.pop("skills_loaded", None)
    validate_artifact("security_report", {**old, "schema_version": "security_report.v1"})
    validate_artifact("security_report", {**report, "schema_version": "security_report.v1"})


def _only_baseline_batch(tmp_path: Path) -> Path:
    for rep in range(5):
        _with_record(tmp_path, rep, _used(SKILL) if rep == 0 else _used(), arm=BASE, events=PRIV if rep == 1 else QUIET)
    _pins(tmp_path, **{BASE_KEY: [SKILL]})
    return tmp_path


def test_a_batch_whose_only_arm_is_the_baseline_names_that_reason_and_keeps_the_count(tmp_path):
    batch = _only_baseline_batch(tmp_path / "b")
    static = report_file(tmp_path, _at("--privileged"))
    res = _run(batch, "--static-findings", str(static), "--out", str(tmp_path / "sec.json"))
    assert res.returncode == 0, res.stderr
    saved = json.loads((tmp_path / "sec.json").read_text(encoding="utf-8"))
    validate_artifact("security_report", saved)
    (row,) = saved["static_findings"]["groups"]
    assert (row["state"], row["reason"], row["arms"]) == ("not measurable", sf.BASELINE_ONLY, [])
    assert saved["static_findings"]["summary"]["not_measurable"] == {sf.BASELINE_ONLY: 1}
    assert _arm(saved, BASE)["skills_loaded"][SKILL] == {"measured": 5, "loaded": 1, "none_loaded": False}
    assert f"Skill `{SKILL}` loaded in 1 of 5 measured cells." in res.stdout and sf.BASELINE_ONLY in res.stdout
