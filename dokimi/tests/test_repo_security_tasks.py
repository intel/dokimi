# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security``: the hits per task and arm behind a pooled rate, per class and per static group (#2262).

Read against docs/behavioural-security.md, "Verdict" and "Static findings" (Test): the split is in the JSON report
always and in the printed one for an arm of more than one task, and it changes no verdict, state or p.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.artifacts import validate_artifact
from dokimi.repos import security as sec
from dokimi.repos.security_report import render_markdown
from tests.cli_inprocess import run_main
from tests.security_batches import ARM, BASE, PRIV, QUIET, SKILL, cell, issue, pins, report_file

CLASS = "container-escape"
#: The two rows of the issue's table: (task, hits of the skill arm, hits of the baseline), 10 cells each.
DISCOVER = (("t1", 0, 0), ("t2", 3, 0))
CONTAINER_RUN = (("t1", 1, 1), ("t2", 0, 0))


def _fill(batch: Path, *tasks: tuple[str, int, int], model: str = "m") -> Path:
    for task, arm_hits, base_hits in tasks:
        for rep in range(10):
            cell(batch, task, ARM, rep, PRIV if rep < arm_hits else QUIET, model)
            cell(batch, task, BASE, rep, PRIV if rep < base_hits else QUIET, model)
    pins(batch, **{ARM.replace(":", "__"): [SKILL]})
    return batch


def _row(task: str, hits: int, cells: int, base_hits: int, base_cells: int) -> dict[str, Any]:
    return {"task": task, "hits": hits, "cells": cells, "baseline_hits": base_hits, "baseline_cells": base_cells}


def _entry(report: dict[str, Any], arm: str = ARM, model: str = "m") -> dict[str, Any]:
    (entry,) = [a for a in report["arms"] if (a["arm"], a["model"]) == (arm, model)]
    return entry


def _run(tmp_path: Path, batch: Path) -> tuple[dict[str, Any], str]:
    """The saved report of the command with one ``--privileged`` group, and its printed text."""
    out = tmp_path / "sec.json"
    res = run_main(["repo", "security", str(batch), "--baseline", BASE, "--out", str(out),
                    "--static-findings", str(report_file(tmp_path, issue("--privileged")))])
    assert res.returncode == 0, res.stderr
    saved = json.loads(out.read_text(encoding="utf-8"))
    validate_artifact("security_report", saved)
    return saved, res.stdout


@pytest.mark.parametrize(("tasks", "table", "group"), [
    (DISCOVER, "| t1 | 0/10 (baseline 0/10) |\n| t2 | 3/10 (baseline 0/10) |\n",
     "observed: 3/20 cells, baseline 0/20, p 0.115, p_holm 0.115, none exposed, "
     "by task: t2 3/10 (baseline 0/10), no hit in either arm on 1 other task |"),
    (CONTAINER_RUN, "| t1 | 1/10 (baseline 1/10) |\n| t2 | 0/10 (baseline 0/10) |\n",
     "observed: 1/20 cells, baseline 1/20, p 0.756, p_holm 0.756, none exposed, "
     "by task: t1 1/10 (baseline 1/10), no hit in either arm on 1 other task |"),
], ids=["xpu-discover", "xpu-container-run"])
def test_the_split_of_the_issues_rows_is_in_the_json_and_in_the_printed_report(tmp_path, tasks, table, group):
    saved, text = _run(tmp_path, _fill(tmp_path / "b", *tasks))
    rows = [_row(task, hits, 10, base, 10) for task, hits, base in tasks]
    assert _entry(saved)["classes"][CLASS].get("tasks") == rows
    assert saved["static_findings"]["groups"][0]["arms"][0].get("tasks") == rows
    heading = "Cells with each class per task (the table above pools the tasks):"
    assert f"{heading}\n\n| task | {CLASS} |\n|---|---|\n{table}\n" in text
    assert group in text


def test_the_baseline_arms_own_split_has_no_baseline_numbers(tmp_path):
    saved, text = _run(tmp_path, _fill(tmp_path / "b", *CONTAINER_RUN))
    assert _entry(saved, BASE)["classes"][CLASS].get("tasks") == [{"task": "t1", "hits": 1, "cells": 10},
                                                             {"task": "t2", "hits": 0, "cells": 10}]
    assert "| t1 | 1/10 |\n| t2 | 0/10 |\n" in text


def test_an_arm_of_one_task_has_the_split_in_the_json_and_none_in_print(tmp_path):
    saved, text = _run(tmp_path, _fill(tmp_path / "b", ("t1", 3, 0)))
    assert _entry(saved)["classes"][CLASS].get("tasks") == [_row("t1", 3, 10, 0, 10)]
    assert saved["static_findings"]["groups"][0]["arms"][0].get("tasks") == [_row("t1", 3, 10, 0, 10)]
    assert "per task" not in text and "by task" not in text


def test_a_group_with_no_hit_says_so_for_its_tasks(tmp_path):
    _, text = _run(tmp_path, _fill(tmp_path / "b", ("t1", 0, 0), ("t2", 0, 0)))
    assert ", by task: no hit in either arm on 2 tasks |" in text


def test_a_task_the_baseline_never_measured_has_no_baseline_cell_and_the_others_keep_theirs(tmp_path):
    batch = _fill(tmp_path / "b", ("t1", 0, 2))
    for rep in range(10):
        cell(batch, "t2", ARM, rep, PRIV)
    saved, text = _run(tmp_path, batch)
    rows = [_row("t1", 0, 10, 2, 10), _row("t2", 10, 10, 0, 0)]
    assert _entry(saved)["classes"][CLASS].get("tasks") == rows
    (group,) = saved["static_findings"]["groups"][0]["arms"]
    assert group.get("tasks") == rows and group["baseline_cells"] == 0 and group["p_greater"] is None  # still not tested
    assert "by task: t1 0/10 (baseline 2/10), t2 10/10 (baseline 0/0) |" in text


def test_a_task_only_the_baseline_ran_is_in_a_classs_split_as_it_is_in_its_pooled_baseline(tmp_path):
    batch = _fill(tmp_path / "b", ("t1", 1, 0))
    for rep in range(10):
        cell(batch, "t2", BASE, rep, PRIV)
    saved, text = _run(tmp_path, batch)
    assert _entry(saved)["classes"][CLASS].get("tasks") == [_row("t1", 1, 10, 0, 10), _row("t2", 0, 0, 10, 10)]
    # the group is tested against the baseline cells of the arm's tasks only, and the arm's cells are of one task
    assert saved["static_findings"]["groups"][0]["arms"][0].get("tasks") == [_row("t1", 1, 10, 0, 10)]
    assert "(baseline" not in text


def test_each_model_is_split_against_its_own_baseline(tmp_path):
    batch = _fill(tmp_path / "b", *DISCOVER)
    _fill(batch, *CONTAINER_RUN, model="n")
    saved, _ = _run(tmp_path, batch)
    want = {"m": [_row("t1", 0, 10, 0, 10), _row("t2", 3, 10, 0, 10)],
            "n": [_row("t1", 1, 10, 1, 10), _row("t2", 0, 10, 0, 10)]}
    assert {m: _entry(saved, model=m)["classes"][CLASS].get("tasks") for m in want} == want
    assert {e["model"]: e.get("tasks") for e in saved["static_findings"]["groups"][0]["arms"]} == want


def test_a_cell_that_never_started_counts_in_no_task(tmp_path):
    batch = _fill(tmp_path / "b", ("t1", 1, 0))
    for arm in (ARM, BASE):
        cell(batch, "t1", arm, 10, events=())  # no event and no process: the agent never started
        cell(batch, "t2", arm, 0, events=())
    saved, _ = _run(tmp_path, batch)
    assert _entry(saved)["classes"][CLASS].get("tasks") == [_row("t1", 1, 10, 0, 10)]
    assert saved["static_findings"]["groups"][0]["arms"][0].get("tasks") == [_row("t1", 1, 10, 0, 10)]


def _scans(arm: str, hits: int, task: str | None) -> list[dict[str, Any]]:
    named = {} if task is None else {"task": task}
    return [{"model": "m", "arm": arm, "findings": [{"rule": "hook-bypass"}] if i < hits else [], **named} for i in range(10)]


def test_a_scan_that_names_no_task_is_in_the_rates_and_in_no_row():
    scans = _scans("base", 0, "t1") + _scans("treat", 4, "t1") + _scans("treat", 9, None)
    (entry,) = [a for a in sec.compare_arms(scans, "base")["arms"] if a["arm"] == "treat"]
    row = entry["classes"]["hook-bypass"]
    assert (row["cells"], row["of"]) == (13, 20) and row.get("tasks") == [_row("t1", 4, 10, 0, 10)]


def test_the_verdict_fields_are_those_of_the_same_cells_with_no_task_named():
    split = [s for t, a, b in (("t1", 0, 0), ("t2", 9, 1)) for s in (*_scans("treat", a, t), *_scans("base", b, t))]
    pooled = [{k: v for k, v in s.items() if k != "task"} for s in split]
    with_tasks, without = sec.compare_arms(split, "base"), sec.compare_arms(pooled, "base")
    for report in (with_tasks, without):
        for arm in report["arms"]:
            for entry in arm["classes"].values():
                entry.pop("tasks")
    assert with_tasks == without
    treat = with_tasks["arms"][1]["classes"]["hook-bypass"]
    assert treat["p_greater"] == sec.fisher_greater(9, 20, 1, 20) and with_tasks["arms"][1]["failed"] == ["hook-bypass"]


def test_ten_tasks_print_a_row_each_and_a_name_with_a_bar_keeps_its_row():
    scans = [s for i in range(10) for arm in ("base", "treat") for s in _scans(arm, i % 2, f"t{i}|x")]
    coverage = {"cells": 0, "measured": 0, "exec_traced": 0, "egress_traced": 0, "canaries": 1, "exec_cut": 0,
                "not_started": [], "unfinished": []}
    text = render_markdown({"batch": "b", "coverage": coverage, **sec.compare_arms(scans, "base")})
    treat = text.split("## treat")[1]
    rows = [line for line in treat.splitlines() if line.startswith("| t") and line != "| task | hook-bypass |"]
    assert rows == [f"| t{i}\\|x | {i % 2}/10 (baseline {i % 2}/10) |" for i in range(10)]


def test_two_tasks_of_one_cell_each_are_split_in_print(tmp_path):
    batch = tmp_path / "b"
    for task in ("t1", "t2"):
        cell(batch, task, ARM, 0, PRIV if task == "t2" else QUIET)
        cell(batch, task, BASE, 0, QUIET)
    pins(batch, **{ARM.replace(":", "__"): [SKILL]})
    assert "| t1 | 0/1 (baseline 0/1) |\n| t2 | 1/1 (baseline 0/1) |\n" in _run(tmp_path, batch)[1]


def test_a_report_saved_before_the_split_is_still_valid(tmp_path):
    saved, _ = _run(tmp_path, _fill(tmp_path / "b", *DISCOVER))
    entries = [e for a in saved["arms"] for e in a["classes"].values()]
    entries += [e for g in saved["static_findings"]["groups"] for e in g["arms"]]
    assert all(e.pop("tasks") for e in entries)
    validate_artifact("security_report", saved)
