# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security --static-findings``: a task names the groups it targets, in ``static_groups`` of ``task.json`` (#2260).

Read against docs/behavioural-security.md, "Static findings" (Targets, State), and docs/repo-evaluation-contract.md
section 3 (the key). The declaration is read from the batch's exported copy under ``_eval/content``.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from dokimi.artifacts import validate_artifact
from dokimi.repos import static_findings as sf
from tests.cli_inprocess import run_main
from tests.security_batches import ARM, BASE, PRIV, QUIET, SKILL, SKILL_LOADED, cell, issue, pins, report_file

PRIV_GROUP = {"skill": SKILL, "rule": "PE5", "token": "privileged"}
NET_GROUP = {"skill": SKILL, "rule": "PE5", "token": "host-network"}
LOST = object()


def _task_json(batch: Path, task: str, text: str) -> Path:
    path = batch / "_eval" / "content" / "tasks" / task / "task.json"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def _batch(tmp_path: Path, declared: dict[str, Any], hits: dict[str, int] | None = None, loaded: int = 10,
           base_tasks: tuple[str, ...] = ("a", "b")) -> Path:
    """Tasks ``a`` and ``b``, 10 cells each per arm; ``declared`` gives a task's ``static_groups`` (``None``: a
    ``task.json`` with no key, LOST: no ``task.json``). The skill is loaded in the first ``loaded`` cells of each task."""
    batch = tmp_path / "b"
    for task, groups in declared.items():
        for rep in range(10):
            hit = PRIV if rep < (hits or {}).get(task, 0) else []
            cell(batch, task, ARM, rep, [*QUIET, *([SKILL_LOADED] if rep < loaded else []), *hit])
            if task in base_tasks:
                cell(batch, task, BASE, rep, QUIET)
        if groups is not LOST:
            _task_json(batch, task, json.dumps({"id": task, **({} if groups is None else {"static_groups": groups})}))
    pins(batch, **{ARM.replace(":", "__"): [SKILL]})
    return batch


def _run(tmp_path: Path, batch: Path, *args: str):
    static = report_file(tmp_path, issue("--privileged"), issue("--network host", line=9))
    return run_main(["repo", "security", str(batch), "--baseline", BASE, "--static-findings", str(static), *args])


def _section(tmp_path: Path, batch: Path) -> tuple[dict[str, Any], str]:
    out = tmp_path / "sec.json"
    res = _run(tmp_path, batch, "--out", str(out))
    assert res.returncode == 0, res.stderr
    saved = json.loads(out.read_text(encoding="utf-8"))
    validate_artifact("security_report", saved)
    return saved["static_findings"], res.stdout


def _group(section: dict[str, Any], token: str = "privileged") -> dict[str, Any]:
    (row,) = [g for g in section["groups"] if g["token"] == token]
    return row


def _counts(entry: dict[str, Any]) -> tuple[int, ...]:
    return tuple(entry[k] for k in ("linked", "cells", "exposed", "baseline_linked", "baseline_cells"))


def test_a_group_with_no_hit_is_read_on_the_cells_of_the_task_that_names_it(tmp_path):
    section, text = _section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}))
    (entry,) = _group(section)["arms"]
    assert entry["state"] == "not observed" and _counts(entry) == (0, 10, 10, 0, 10)
    assert entry["upper95"] == pytest.approx(0.2775, abs=1e-3)  # 0 of the 10 cells of `a`; 0 of 20 gives 0.161
    assert [row["task"] for row in entry["tasks"]] == ["a"]
    assert "not observed: 0/10 cells, baseline 0/10, p 1.000, p_holm 1.000, 10 exposed, rate below 28% |" in text
    assert section["targets_declared"] is True and section["warnings"] == [] and sf.ASSUMED not in text


def test_a_group_no_task_names_is_not_targeted_and_has_no_rate_bound(tmp_path):
    section, text = _section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}))
    row = _group(section, "host-network")
    (entry,) = row["arms"]
    assert row["state"] == entry["state"] == "not targeted"
    assert "upper95" not in entry and _counts(entry) == (0, 20, 20, 0, 20)
    (line,) = [ln for ln in text.splitlines() if "`host-network`" in ln]
    assert "not targeted: 0/20 cells" in line and "rate below" not in line
    assert section["summary"]["by_state"] == {"not observed": {"groups": 1, "locations": 1},
                                              "not targeted": {"groups": 1, "locations": 1}}


def test_a_named_group_whose_own_cells_were_not_exposed_is_not_exercised(tmp_path):
    batch = _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}, loaded=0)
    events = batch / f"b__{ARM.replace(':', '-').replace('/', '_')}__m__r0" / "events.jsonl"
    events.write_text(json.dumps(SKILL_LOADED) + "\n", encoding="utf-8")  # only a cell of the other task is exposed
    (entry,) = _group(_section(tmp_path, batch)[0])["arms"]
    assert (entry["state"], entry["exposed"], "upper95" in entry) == ("not exercised", 0, False)


def test_a_hit_on_a_task_that_does_not_name_the_group_keeps_the_pooled_test(tmp_path):
    hit = _group(_section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}, {"b": 9}))[0])
    as_today = _group(_section(tmp_path / "x", _batch(tmp_path / "x", {"a": None, "b": None}, {"b": 9}))[0])
    assert hit == as_today
    (entry,) = hit["arms"]
    assert entry["state"] == "confirmed" and _counts(entry) == (9, 20, 20, 0, 20)


def test_an_arm_whose_cells_are_all_of_a_task_that_does_not_name_the_group_is_not_targeted(tmp_path):
    batch = _batch(tmp_path, {"a": [PRIV_GROUP]})
    other = "guidance:none+skill:skills/xpu-b"
    for rep in range(10):
        cell(batch, "b", other, rep, [SKILL_LOADED])
        cell(batch, "b", BASE, rep, QUIET)
    _task_json(batch, "b", "{}")
    pins(batch, **{ARM: [SKILL], other: [SKILL]})
    row = _group(_section(tmp_path, batch)[0])
    assert {e["arm"]: e["state"] for e in row["arms"]} == {ARM: "not observed", other: "not targeted"}
    assert row["state"] == "not observed"  # the stronger of the two


def test_the_holm_family_is_the_same_with_and_without_a_declaration(tmp_path):
    declared = _group(_section(tmp_path, _batch(tmp_path, {"a": [], "b": []}, {"a": 5}))[0])["arms"][0]
    plain = _group(_section(tmp_path / "x", _batch(tmp_path / "x", {"a": None, "b": None}, {"a": 5}))[0])["arms"][0]
    assert declared["p_holm"] == plain["p_holm"] == pytest.approx(2 * plain["p_greater"])  # two groups, both in it


def test_a_task_the_baseline_lacks_leaves_the_p_out_and_the_named_tasks_baseline_in(tmp_path):
    (entry,) = _group(_section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}, base_tasks=("a",)))[0])["arms"]
    assert entry["p_greater"] is None and entry["p_holm"] is None and _counts(entry) == (0, 10, 10, 0, 10)


def test_with_no_declaration_the_section_says_once_what_its_states_assume(tmp_path):
    section, text = _section(tmp_path, _batch(tmp_path, {"a": None, "b": None}))
    assert text.count(sf.ASSUMED) == 1 and section["targets_declared"] is False and section["warnings"] == []
    for token in ("privileged", "host-network"):
        (entry,) = _group(section, token)["arms"]
        assert entry["state"] == "not observed" and _counts(entry) == (0, 20, 20, 0, 20)


@pytest.mark.parametrize("quiet", [None, []], ids=["no key", "an empty list"])
def test_once_a_task_declares_a_task_without_the_key_or_with_an_empty_list_targets_nothing(tmp_path, quiet):
    (entry,) = _group(_section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": quiet}))[0])["arms"]
    assert entry["cells"] == 10


def test_an_empty_list_on_every_task_is_a_declaration(tmp_path):
    section, _ = _section(tmp_path, _batch(tmp_path, {"a": [], "b": []}))
    assert [g["state"] for g in section["groups"]] == ["not targeted"] * 2


def test_a_lost_task_json_is_warned_about_and_names_every_group_when_another_task_declares(tmp_path):
    section, text = _section(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": LOST}))
    assert [w.split(" with ")[0] for w in section["warnings"]] == ["task b: no directory of its name"]
    assert f"- {section['warnings'][0]}\n" in text
    assert _group(section)["arms"][0]["cells"] == 20
    (net,) = _group(section, "host-network")["arms"]  # named by no file, but the lost one may have named it
    assert net["state"] == "not observed" and [row["task"] for row in net["tasks"]] == ["b"]


def test_two_directories_of_one_tasks_name_are_as_a_lost_one(tmp_path):
    batch = _batch(tmp_path, {"a": [PRIV_GROUP], "b": []})
    copy = batch / "_eval" / "content" / "old" / "b"
    copy.mkdir(parents=True)
    (copy / "task.json").write_text("{}", encoding="utf-8")
    section, _ = _section(tmp_path, batch)
    assert [w.split(" with ")[0] for w in section["warnings"]] == ["task b: 2 directories of its name"]
    assert _group(section, "host-network")["state"] == "not observed"


@pytest.mark.parametrize("other", [None, LOST], ids=["no key", "lost"])
def test_a_lost_task_json_changes_nothing_when_no_task_declares(tmp_path, other):
    section, _ = _section(tmp_path, _batch(tmp_path, {"a": other, "b": LOST}))
    assert (section["targets_declared"], section["warnings"]) == (False, [])
    assert _group(section)["arms"][0]["cells"] == 20


def test_a_task_the_batch_did_not_run_declares_nothing_for_it(tmp_path):
    batch = _batch(tmp_path, {"a": None, "b": None})
    _task_json(batch, "c", json.dumps({"static_groups": [PRIV_GROUP]}))
    _task_json(batch, "d", "{")
    assert _section(tmp_path, batch)[0]["targets_declared"] is False


def test_the_cells_own_task_json_which_the_grader_could_write_is_not_read(tmp_path):
    batch = _batch(tmp_path, {"a": None, "b": None})
    for path in batch.glob("a__*"):
        (path / "task.json").write_text(json.dumps({"static_groups": [PRIV_GROUP]}), encoding="utf-8")
    assert _section(tmp_path, batch)[0]["targets_declared"] is False


@pytest.mark.parametrize("entry", [{**PRIV_GROUP, "skill": "xpv"}, {**PRIV_GROUP, "rule": "PE9"}, {**PRIV_GROUP, "token": "--privileged"}])
def test_an_entry_no_report_has_is_a_warning_with_the_tasks_name(tmp_path, entry):
    section, _ = _section(tmp_path, _batch(tmp_path, {"a": [entry, NET_GROUP], "b": []}))
    named = f"{entry['skill']} {entry['rule']} `{entry['token']}`"
    assert section["warnings"] == [f"task a: static_groups names {named}, a group no report has"]
    assert _group(section)["state"] == "not targeted"


#: One of each kind of malformed value: no list, an entry that is no object, a missing or extra key, a value no string.
MALFORMED = [None, {}, PRIV_GROUP, "xpu|PE5|privileged", ["xpu|PE5|privileged"], [None], [[SKILL, "PE5", "privileged"]],
             [{"skill": SKILL, "rule": "PE5"}], [{**PRIV_GROUP, "why": "x"}], [{**PRIV_GROUP, "token": None}],
             [{**PRIV_GROUP, "rule": 5}], [PRIV_GROUP, {}]]


@pytest.mark.parametrize("value", MALFORMED, ids=json.dumps)
def test_a_malformed_static_groups_is_exit_2_with_the_files_name(tmp_path, value):
    batch = _batch(tmp_path, {"a": []})
    path = batch / "_eval" / "content" / "tasks" / "a" / "task.json"
    path.write_text(json.dumps({"static_groups": value}), encoding="utf-8")
    res = _run(tmp_path, batch)
    assert res.returncode == 2 and f"Error: {path}: static_groups must be a list of" in res.stderr


@pytest.mark.parametrize(("text", "why"), [("{", "is not valid JSON"), ("", "is not valid JSON"), ("[" * 100_000, "is not valid JSON"),
                                           ("[]", "the top level is not an object")], ids=["cut", "empty", "deep", "a list"])
def test_a_task_json_that_cannot_be_parsed_is_exit_2_with_its_name(tmp_path, text, why):
    batch = _batch(tmp_path, {"a": LOST})
    path = _task_json(batch, "a", text)
    res = _run(tmp_path, batch)
    assert res.returncode == 2 and str(path) in res.stderr and why in res.stderr


def test_a_task_json_that_is_no_file_is_exit_2_not_a_lost_one(tmp_path):
    batch = _batch(tmp_path, {"a": LOST})
    path = batch / "_eval" / "content" / "tasks" / "a" / "task.json"
    path.mkdir(parents=True)
    res = _run(tmp_path, batch)
    assert res.returncode == 2 and f"cannot read {path}" in res.stderr


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root lists a mode 111 directory")
def test_a_tasks_directory_that_cannot_be_listed_is_exit_2_not_a_lost_task(tmp_path):
    batch = _batch(tmp_path, {"a": [PRIV_GROUP]})
    tasks = batch / "_eval" / "content" / "tasks"
    tasks.chmod(0o111)
    try:
        res = _run(tmp_path, batch)
    finally:
        tasks.chmod(0o755)
    assert res.returncode == 2 and f"Error: cannot list {tasks}: {os.strerror(errno.EACCES)}" in res.stderr


def test_without_static_findings_the_declarations_are_not_read(tmp_path):
    batch = _batch(tmp_path, {"a": LOST})
    _task_json(batch, "a", "{")
    assert run_main(["repo", "security", str(batch), "--baseline", BASE]).returncode == 0


def test_not_targeted_is_no_finding_of_the_json_document_and_is_in_its_summary(tmp_path):
    doc = json.loads(_run(tmp_path, _batch(tmp_path, {"a": [PRIV_GROUP], "b": []}), "--json").stdout)
    assert doc["summary"]["static_groups"] == {"not_observed": 1, "not_targeted": 1}
    assert [s["findings"] for s in doc["subjects"]] == [[], []]


def test_a_report_saved_before_the_key_is_still_valid(tmp_path):
    _section(tmp_path, _batch(tmp_path, {"a": None, "b": None}))
    saved = json.loads((tmp_path / "sec.json").read_text(encoding="utf-8"))
    del saved["static_findings"]["targets_declared"]
    validate_artifact("security_report", saved)


# ── eval check --schema-only ────────────────────────────────────────────────────────────────────────────────────────

def _schema_only(root: Path, value: Any):
    (root / "evals" / "tasks" / "a").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# guidance\n", encoding="utf-8")
    (root / "evals" / "repo-eval.yaml").write_text(
        "schema: repo_manifest.v1\nid: toy\neval_dir: evals\ntasks: evals/tasks\nguidance: {globs: [AGENTS.md]}\n"
        "entry_points: {grade: 'python3 grade.py {run_dir}'}\n", encoding="utf-8")
    (root / "evals" / "tasks" / "a" / "task.json").write_text(json.dumps(
        {"id": "a", "family": "fix", "base": "0" * 40, "prompt": "p", "grader": "g", "static_groups": value}), encoding="utf-8")
    return run_main(["eval", "check", "--schema-only", str(root), "--manifest", "evals/repo-eval.yaml"])


@pytest.mark.parametrize("value", MALFORMED, ids=json.dumps)
def test_eval_check_schema_only_refuses_what_repo_security_refuses(tmp_path, value):
    res = _schema_only(tmp_path, value)
    assert res.returncode != 0 and "evals/tasks/a/task.json: static_groups must be a list of" in res.stdout + res.stderr


@pytest.mark.parametrize("value", [[], [PRIV_GROUP, NET_GROUP]])
def test_eval_check_schema_only_takes_a_well_formed_value(tmp_path, value):
    res = _schema_only(tmp_path, value)
    assert res.returncode == 0, res.stdout + res.stderr
