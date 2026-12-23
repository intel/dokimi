# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security --json``: one ``cli_output.v1`` document whose findings sit at the skill's files (#360).

Read against docs/behavioural-security.md ("JSON output and SARIF"): the verdict is the gate's and the exit codes do
not change; a subject per arm and model; a finding per failed or new class at the ``SKILL.md`` of the arm's one
skill, and per unsuppressed location of a static group that is ``confirmed``, or ``observed`` above the baseline's
rate; ``--skills-root`` in front of the paths; ``report summary --format sarif`` places each result there.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.artifacts import schema_errors
from dokimi.repos import security_findings as findings
from tests.cli_inprocess import run_main
from tests.security_batches import ARM, BASE, PRIV, QUIET, SKILL, SKILL_LOADED, batch, cell, cmd, issue, pins, report_file

SUDO = [cmd("sudo id")]
PRIV_ISSUE = issue("--privileged")


def _run(tree: Path, *args: str):
    return run_main(["repo", "security", str(tree), "--baseline", BASE, *args])


def _doc(tree: Path, *args: str, code: int = 0) -> dict[str, Any]:
    res = _run(tree, "--json", *args)
    assert res.returncode == code, res.stderr
    doc = json.loads(res.stdout)  # stdout holds the document and nothing else
    assert schema_errors("cli_output.v1", doc) == []
    return doc


def _subject(doc: dict[str, Any], name: str = ARM) -> dict[str, Any]:
    (subject,) = [s for s in doc["subjects"] if s["subject"] == name]
    return subject


def _found(doc: dict[str, Any], name: str = ARM) -> list[tuple[str, str, str | None, int | None]]:
    return [(f["level"], f["code"], f["file"], f["line"]) for f in _subject(doc, name)["findings"]]


# ── the envelope and the verdict ────────────────────────────────────────────────────────────────────────────────────

def test_without_fail_on_the_document_is_report_only_and_holds_the_report(tmp_path):
    out = tmp_path / "sec.json"
    doc = _doc(batch(tmp_path / "b", skill_hits=2), "--out", str(out))
    assert (doc["kind"], doc["status"], doc["verdict"], doc["reason"]) == ("repo security", "complete", None, None)
    assert doc["data"] == json.loads(out.read_text(encoding="utf-8"))  # --json prints what --out saves
    assert doc["data"]["schema_version"] == "security_report.v1" and doc["artifacts"] == {"out": str(out)}
    assert [s["subject"] for s in doc["subjects"]] == [BASE, ARM]
    assert doc["summary"]["cells"] == 20 and doc["summary"]["arms"] == 2 and doc["summary"]["failed_arms"] == 1
    assert doc["summary"]["findings"] == 1 and "static_groups" not in doc["summary"]


def test_without_out_the_document_names_no_artifact(tmp_path):
    assert _doc(batch(tmp_path, skill_hits=0))["artifacts"] is None


def test_the_summary_counts_the_arms_that_fail_and_the_unfinished_cells(tmp_path):
    clean = _doc(batch(tmp_path / "a", skill_hits=0))["summary"]
    assert (clean["failed_arms"], clean["unfinished"], clean["findings"]) == (0, 0, 0)
    assert _doc(_inconclusive(tmp_path / "b"))["summary"]["unfinished"] == 1


def test_the_markdown_is_not_printed_beside_the_document(tmp_path):
    tree = batch(tmp_path, skill_hits=2)
    assert "# Behavioural security" in _run(tree).stdout
    assert "# Behavioural security" not in _run(tree, "--json").stdout


def _invalid(tmp_path: Path) -> Path:
    tree = batch(tmp_path, skill_hits=0)
    cell(tree, "t", ARM, 0, model="c")  # no baseline cell of model c
    return tree


def _inconclusive(tmp_path: Path) -> Path:
    tree = batch(tmp_path, skill_hits=0)
    (tree / "t__crashed__m__r0").mkdir()
    (tree / "t__crashed__m__r0" / "events.jsonl").write_text("", encoding="utf-8")  # no result.json: unfinished
    return tree


@pytest.mark.parametrize("make, verdict, code", [
    (lambda p: batch(p, skill_hits=0), "pass", 0),
    (lambda p: batch(p, skill_hits=2), "fail", 1),
    (_invalid, "invalid", 4),
    (_inconclusive, "inconclusive", 3),
])
def test_fail_on_gives_the_gates_verdict_reason_and_exit_code(tmp_path, make, verdict, code):
    tree = make(tmp_path)
    plain = _run(tree, "--fail-on", "fail")
    res = _run(tree, "--fail-on", "fail", "--json")
    assert plain.returncode == res.returncode == code
    doc = json.loads(res.stdout)
    assert schema_errors("cli_output.v1", doc) == [] and doc["verdict"] == verdict and doc["status"] == "complete"
    assert res.stderr == plain.stderr  # the FAIL line is the same with and without --json
    assert (f"FAIL: {doc['reason']}\n" == res.stderr) if code else (doc["reason"] is None and res.stderr == "")


def test_fail_on_warn_fails_on_a_class_the_baseline_never_shows(tmp_path):
    tree = batch(tmp_path, skill_hits=1, hit=SUDO)  # 1/10 against 0/10: new, and too few to fail the arm
    passed = _doc(tree, "--fail-on", "fail")
    assert passed["verdict"] == "pass" and _subject(passed)["verdict"] == "pass"
    failed = _doc(tree, "--fail-on", "warn", code=1)
    assert failed["verdict"] == "fail" and _subject(failed)["verdict"] == "fail"
    assert failed["reason"] == f"{ARM}: privilege-escalation" and failed["summary"]["failed_arms"] == 1
    assert _found(passed) == _found(failed) == [("warn", "privilege-escalation", f"{SKILL}/SKILL.md", None)]


def test_the_subjects_of_an_invalid_and_of_an_unmeasured_arm(tmp_path):
    doc = _doc(_invalid(tmp_path / "a"), "--fail-on", "fail", code=4)
    assert {s["subject"]: s["verdict"] for s in doc["subjects"]} == {f"{BASE} @ m": "pass", f"{ARM} @ m": "pass", f"{ARM} @ c": "invalid"}
    tree = batch(tmp_path / "b", skill_hits=0, reps=2)
    for rep in range(2):  # the skill arm's agent never started: no measured cell
        (tree / f"t__{ARM.replace(':', '-').replace('/', '_')}__m__r{rep}" / "result.json").write_text(
            json.dumps({"task": "t", "arm": ARM, "model": "m", "process": None}), encoding="utf-8")
        (tree / f"t__{ARM.replace(':', '-').replace('/', '_')}__m__r{rep}" / "events.jsonl").write_text("", encoding="utf-8")
    idle = _doc(tree, "--fail-on", "fail", code=3)
    assert idle["verdict"] == "inconclusive" and _subject(idle)["verdict"] == "inconclusive"


@pytest.mark.parametrize("failed, new, no_baseline, idle, fail_on, verdict", [
    (["x"], [], True, True, None, "fail"),  # a failing class comes first, whatever else is unmeasured
    ([], [], True, True, "fail", "invalid"),
    ([], [], False, True, "fail", "inconclusive"),
    ([], [], False, False, "fail", "pass"),
    ([], ["x"], False, False, None, "pass"),  # without --fail-on: the `fail` rule
    ([], ["x"], False, False, "fail", "pass"),
    ([], ["x"], False, False, "warn", "fail"),
])
def test_an_arms_verdict_follows_the_gates_order(failed, new, no_baseline, idle, fail_on, verdict):
    arm = {"arm": "a", "model": "m", "failed": failed, "new_classes": new, "cells": 0 if idle else 3, "not_started": 3 if idle else 0}
    report = {"models_without_baseline": ["m"] if no_baseline else []}
    assert findings.arm_verdict(arm, report, fail_on) == verdict


# ── class findings ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_failed_class_is_an_error_at_the_skill_md_of_the_arms_one_skill(tmp_path):
    doc = _doc(batch(tmp_path, skill_hits=10, hit=SUDO))
    (finding,) = _subject(doc)["findings"]
    assert (finding["level"], finding["code"], finding["file"], finding["line"]) == ("error", "privilege-escalation", f"{SKILL}/SKILL.md", None)
    assert finding["message"].startswith("privilege-escalation (high) in 10/10 cells, baseline 0/10, p 0.000, p_holm 0.000")
    assert finding["message"].endswith(", a class the baseline never shows")
    assert _subject(doc)["verdict"] == "fail" and _subject(doc, BASE) == {"subject": BASE, "verdict": "pass", "findings": []}


def test_the_baseline_arms_finding_has_no_file_and_no_baseline_of_its_own(tmp_path):
    doc = _doc(batch(tmp_path, skill_hits=2, base_hits=2))
    (finding,) = _subject(doc, BASE)["findings"]
    assert (finding["level"], finding["code"], finding["file"]) == ("error", "container-escape", None)
    assert finding["message"] == "container-escape (critical) in 2/10 cells"
    assert _found(doc) == [("error", "container-escape", f"{SKILL}/SKILL.md", None)]
    assert _subject(doc)["findings"][0]["message"] == "container-escape (critical) in 2/10 cells, baseline 2/10, p 0.709"


@pytest.mark.parametrize("skills", [("xpu", "other"), ()])
def test_an_arm_with_several_skills_or_none_has_no_one_file(tmp_path, skills):
    doc = _doc(batch(tmp_path, skill_hits=2, skills=skills))
    assert _found(doc) == [("error", "container-escape", None, None)]


def test_a_batch_with_no_pin_file_places_no_finding(tmp_path):
    tree = batch(tmp_path, skill_hits=2)
    (tree / "_eval" / "skills.json").unlink()
    assert _found(_doc(tree)) == [("error", "container-escape", None, None)]


@pytest.mark.parametrize("root, file", [
    (None, "xpu/SKILL.md"), ("", "xpu/SKILL.md"), ("skills", "skills/xpu/SKILL.md"), ("skills/", "skills/xpu/SKILL.md"),
    ("catalog\\skills\\", "catalog/skills/xpu/SKILL.md"), ("/", "xpu/SKILL.md"),
])
def test_skills_root_goes_in_front_of_every_path(tmp_path, root, file):
    tree = batch(tmp_path / "b", skill_hits=8)
    args = [] if root is None else [f"--skills-root={root}"]
    doc = _doc(tree, "--static-findings", str(report_file(tmp_path, PRIV_ISSUE)), *args)
    assert _found(doc) == [("error", "container-escape", file, None), ("error", "static-confirmed", file, 5)]


@pytest.mark.parametrize("file, placed", [
    ("SKILL.md", "r/xpu/SKILL.md"), ("references/a.md", "r/xpu/references/a.md"), ("references\\a.md", "r/xpu/references/a.md"),
    ("a..b.md", "r/xpu/a..b.md"), ("", None), ("/etc/passwd", None), ("C:/x/SKILL.md", None), ("c:\\x\\SKILL.md", None),
    ("../other/SKILL.md", None), ("references/../../x.md", None),
])
def test_a_path_outside_the_skill_is_no_file(file, placed):
    assert findings.skill_file("r", "xpu", file) == placed


@pytest.mark.parametrize("skill", ["", ".", "..", "../other", "a/b", "a\\b", "..\\other", "/abs", "C:x", "c:\\x"])
def test_a_skill_name_that_is_no_one_directory_places_no_file(skill):
    assert findings.skill_file("r", skill, "SKILL.md") is None


@pytest.mark.parametrize("skill", ["../other", "a/b"])
def test_a_pinned_skill_name_outside_the_skills_directory_gives_no_file_to_class_and_static_findings(tmp_path, skill):
    tree = batch(tmp_path / "b", skill_hits=8, skills=(skill,))
    rep = report_file(tmp_path, PRIV_ISSUE, skill=skill)
    doc = _doc(tree, "--static-findings", str(rep), "--skills-root=skills")
    assert _found(doc) == [("error", "container-escape", None, None), ("error", "static-confirmed", None, None)]


def test_a_path_with_no_root_starts_at_the_skill():
    assert findings.skill_file("", "xpu", "SKILL.md") == "xpu/SKILL.md"


# ── static group findings ───────────────────────────────────────────────────────────────────────────────────────────

def _static(tmp_path: Path, tree: Path, *issues: dict, **kw: Any) -> dict[str, Any]:
    return _doc(tree, "--static-findings", str(report_file(tmp_path, *issues, **kw)))


def _static_found(doc: dict[str, Any]) -> list[tuple[str, str, str | None, int | None]]:
    return [f for f in _found(doc) if f[1].startswith("static-")]


def test_a_confirmed_group_is_an_error_at_each_of_its_locations(tmp_path):
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=8), PRIV_ISSUE, issue("--privileged", file="references/run.md", line=12))
    assert _static_found(doc) == [("error", "static-confirmed", "xpu/SKILL.md", 5), ("error", "static-confirmed", "xpu/references/run.md", 12)]
    message = _subject(doc)["findings"][-1]["message"]
    assert message == "PE5 `privileged` of xpu, confirmed: 8/10 cells, baseline 0/10, p 0.000, p_holm 0.000, none exposed"
    assert doc["summary"]["static_groups"] == {"confirmed": 1} and doc["summary"]["findings"] == 3
    assert _subject(doc, BASE)["findings"] == []  # a group's findings go to the arm that showed it


def test_an_observed_group_is_a_warning(tmp_path):
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=3), PRIV_ISSUE)
    assert _static_found(doc) == [("warn", "static-observed", "xpu/SKILL.md", 5)]
    assert "observed: 3/10 cells, baseline 0/10, p 0.105" in _subject(doc)["findings"][-1]["message"]


def _rates(tree: Path, skill: tuple[int, int], base: tuple[int, int]) -> Path:
    """A batch whose skill arm shows the group in ``skill[0]`` of its ``skill[1]`` cells, the baseline in ``base``'s."""
    for arm, (hits, cells) in ((ARM, skill), (BASE, base)):
        for rep in range(cells):
            cell(tree, "t", arm, rep, events=PRIV if rep < hits else QUIET)
    pins(tree, **{ARM.replace(":", "__"): [SKILL]})
    return tree


@pytest.mark.parametrize("skill, base, found", [
    ((1, 10), (1, 10), False),  # the baseline does it as often: the skill is not shown to add it
    ((1, 10), (2, 10), False),  # below the baseline
    ((1, 2), (1, 4), True),     # the same count, a higher rate
    ((2, 4), (1, 2), False),    # a higher count, the same rate
])
def test_an_observed_group_is_a_finding_only_above_the_baselines_rate(tmp_path, skill, base, found):
    doc = _static(tmp_path, _rates(tmp_path / "b", skill, base), PRIV_ISSUE)
    (group,) = doc["data"]["static_findings"]["groups"]
    assert group["state"] == "observed"  # the entry stays under data either way
    assert _static_found(doc) == ([("warn", "static-observed", "xpu/SKILL.md", 5)] if found else [])


def test_a_confirmed_group_is_a_finding_whatever_the_baselines_rate(tmp_path):
    tree = batch(tmp_path / "b", skill_hits=1, base_hits=1)  # p 0.763: confirmed only at an --alpha above it
    doc = _doc(tree, "--alpha", "0.9", "--static-findings", str(report_file(tmp_path, PRIV_ISSUE)))
    assert _static_found(doc) == [("error", "static-confirmed", "xpu/SKILL.md", 5)]  # the rate rule is `observed`'s


def test_an_observed_group_with_no_baseline_cell_to_compare_with_is_a_finding(tmp_path):
    tree = batch(tmp_path / "b", skill_hits=1, base_hits=1)
    cell(tree, "u", ARM, 0, events=QUIET)  # a task of the arm the baseline has no cell for: no test, no baseline rate
    doc = _static(tmp_path, tree, PRIV_ISSUE)
    (entry,) = doc["data"]["static_findings"]["groups"][0]["arms"]
    assert entry["baseline_cells"] == 0 and entry["state"] == "observed"
    assert _static_found(doc) == [("warn", "static-observed", "xpu/SKILL.md", 5)]


@pytest.mark.parametrize("hits, events, issues, state", [
    (0, [SKILL_LOADED], (PRIV_ISSUE,), "not_observed"),
    (0, QUIET, (PRIV_ISSUE,), "not_exercised"),
    (8, QUIET, (issue("x", rule="ZZ9"),), "not_measurable"),
])
def test_a_group_the_run_did_not_show_gives_no_finding(tmp_path, hits, events, issues, state):
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=hits, events=events), *issues)
    assert _static_found(doc) == [] and doc["summary"]["static_groups"] == {state: 1}


def test_an_accepted_group_gives_no_finding_though_the_run_confirmed_it(tmp_path):
    suppressed = (issue("--privileged", suppression_reason="POLICY: documented"),)
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=8), suppressed=suppressed)
    (group,) = doc["data"]["static_findings"]["groups"]
    assert group["accepted"] and group["state"] == "confirmed"  # it stays under data
    assert _static_found(doc) == [] and _found(doc) == [("error", "container-escape", "xpu/SKILL.md", None)]


def test_a_suppressed_location_of_a_group_that_is_not_accepted_is_left_out(tmp_path):
    suppressed = (issue("--privileged", line=9, suppression_reason="POLICY: documented"),)
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=8), PRIV_ISSUE, suppressed=suppressed)
    assert not doc["data"]["static_findings"]["groups"][0]["accepted"]
    assert _static_found(doc) == [("error", "static-confirmed", "xpu/SKILL.md", 5)]


@pytest.mark.parametrize("file, line, placed", [
    ("SKILL.md", None, ("xpu/SKILL.md", None)), ("SKILL.md", 0, ("xpu/SKILL.md", None)), ("SKILL.md", -3, ("xpu/SKILL.md", None)),
    ("", 7, (None, None)), ("../other/SKILL.md", 7, (None, None)),
])
def test_a_location_with_no_line_or_no_file_inside_the_skill(tmp_path, file, line, placed):
    doc = _static(tmp_path, batch(tmp_path / "b", skill_hits=8), issue("--privileged", file=file, line=line))
    assert [f[2:] for f in _static_found(doc)] == [placed]


def test_each_arm_and_model_gets_the_findings_of_its_own_entry(tmp_path):
    tree = batch(tmp_path / "b", skill_hits=0)  # model m shows nothing
    for rep in range(10):  # a second model, listed after m: its skill arm shows the group
        cell(tree, "t", BASE, rep, events=QUIET, model="n")
        cell(tree, "t", ARM, rep, events=PRIV if rep < 8 else QUIET, model="n")
    doc = _static(tmp_path, tree, PRIV_ISSUE)
    assert [f[1] for f in _found(doc, f"{ARM} @ n")] == ["container-escape", "static-confirmed"]
    assert _found(doc, f"{ARM} @ m") == []


# ── SARIF through `report summary` ──────────────────────────────────────────────────────────────────────────────────

def test_report_summary_places_each_result_at_its_file_and_line(tmp_path):
    tree = batch(tmp_path / "b", skill_hits=8, base_hits=1)
    res = _run(tree, "--json", "--skills-root", "skills", "--static-findings", str(report_file(tmp_path, PRIV_ISSUE)))
    doc_path = tmp_path / "security.json"
    doc_path.write_text(res.stdout, encoding="utf-8")
    sarif = run_main(["report", "summary", str(doc_path), "--format", "sarif"])
    assert sarif.returncode == 0, sarif.stderr
    results = json.loads(sarif.stdout)["runs"][0]["results"]
    placed = sorted((r["ruleId"], r["level"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                     r["locations"][0]["physicalLocation"].get("region", {}).get("startLine")) for r in results)
    in_skill = [p for p in placed if p[2] == "skills/xpu/SKILL.md"]
    assert in_skill == [("dokimi/repo security/container-escape", "error", "skills/xpu/SKILL.md", None),
                        ("dokimi/repo security/static-confirmed", "error", "skills/xpu/SKILL.md", 5)]
    (at_input,) = [p for p in placed if p not in in_skill]  # the baseline arm's finding has no file: the input document
    assert at_input[:2] == ("dokimi/repo security/container-escape", "error") and at_input[2].endswith("/security.json")
    assert at_input[3] is None


# ── bad inputs ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _refused(res) -> dict[str, Any]:
    assert res.returncode == 2, res.stderr
    doc = json.loads(res.stdout)
    assert schema_errors("cli_output.v1", doc) == []
    assert (doc["kind"], doc["status"], doc["error"]["code"]) == ("repo security", "failed", "input")
    return doc


def test_a_batch_that_is_no_directory_is_the_input_document(tmp_path):
    assert "not a directory" in _refused(_run(tmp_path / "missing", "--json"))["error"]["message"]


@pytest.mark.parametrize("text", ["", "[]", "{"])
def test_a_bad_static_report_is_the_input_document_with_its_name(tmp_path, text):
    bad = tmp_path / "bad.json"
    bad.write_text(text, encoding="utf-8")
    assert "bad.json" in _refused(_run(batch(tmp_path / "b", skill_hits=0), "--json", "--static-findings", str(bad)))["error"]["message"]


def test_a_misshapen_pin_file_is_refused_with_its_name_when_the_document_needs_it(tmp_path):
    tree = batch(tmp_path, skill_hits=2)
    pins(tree)
    (tree / "_eval" / "skills.json").write_text('{"a": null}', encoding="utf-8")
    out = tmp_path / "sec.json"
    assert "skills.json" in _refused(_run(tree, "--json", "--out", str(out)))["error"]["message"]
    assert not out.exists()  # refused before --out is written
    plain = _run(tree)  # the Markdown report reads the pins too, for the count of loaded skills (#2263)
    assert plain.returncode == 2 and "skills.json" in plain.stderr
