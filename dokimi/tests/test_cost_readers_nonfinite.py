# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A cost is a finite number >= 0 and not a bool; anything else is unknown (#1798).

Three readers took a cost from a JSON value with ``isinstance(cost, (int, float))`` or no check:
BenchFlow's ``parse_result``, the task-runs report's ``_aggregate_cells`` and the trigger probe's
``run_query``. A NaN, an infinity, a negative number or ``true`` reached ``metrics.cost_usd`` or a total.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from dokimi import process
from dokimi.harnesses import trigger_probe as tp
from dokimi.harnesses.benchflow import parse_result
from dokimi.report.task_runs_report import _aggregate_cells

# (id, value in the JSON, the cost it stands for: None when unknown)
COSTS: list[Any] = [
    pytest.param(math.nan, None, id="nan"),
    pytest.param(math.inf, None, id="infinity"),
    pytest.param(-math.inf, None, id="minus-infinity"),
    pytest.param(-10, None, id="negative"),
    pytest.param("0.5", None, id="string"),
    pytest.param(True, None, id="true"),
    pytest.param(None, None, id="null"),
    pytest.param(10**400, None, id="int-past-float-range"),
    pytest.param(0.5, 0.5, id="valid"),
    pytest.param(0, 0.0, id="zero"),
]


@pytest.mark.parametrize(("value", "want"), COSTS)
def test_benchflow_keeps_only_a_valid_cost(value, want):
    _, metrics = parse_result({"agent_result": {"cost_usd": value}})
    if want is None:
        assert "cost_usd" not in metrics
    else:
        assert metrics["cost_usd"] == want and isinstance(metrics["cost_usd"], float)


@pytest.mark.parametrize(("value", "want"), COSTS)
def test_a_cell_sums_only_the_repeats_with_a_valid_cost(value, want):
    rows = [{"task": "t", "harness": "h", "passed": True, "metrics": {"cost_usd": 0.5}},
            {"task": "t", "harness": "h", "passed": True, "metrics": {"cost_usd": value}}]
    _, cell = _aggregate_cells(rows)
    got = cell[("t", "h")]
    assert got["cost"] == 0.5 + (want or 0.0)
    assert got["detail"][0]["cost"] == 0.5
    assert got["detail"][1]["cost"] == want


@pytest.mark.parametrize("value", [v.values[0] for v in COSTS if v.values[1] is None])
def test_a_cell_with_no_valid_repeat_has_no_cost(value):
    rows = [{"task": "t", "harness": "h", "passed": True, "metrics": {"cost_usd": value}}]
    _, cell = _aggregate_cells(rows)
    assert cell[("t", "h")]["cost"] is None
    assert cell[("t", "h")]["detail"][0]["cost"] is None


def _catalog(tmp_path: Path) -> Path:
    d = tmp_path / "cat" / "sum-fast"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: sum-fast\ndescription: Use for sums.\n---\nbody\n", encoding="utf-8")
    return tmp_path / "cat"


@pytest.mark.parametrize(("value", "want"), COSTS)
def test_the_probe_reports_only_a_valid_cost(tmp_path, value, want):
    stream = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                         "total_cost_usd": value, "num_turns": 1}) + "\n"

    def runner(argv, **kw):
        return process.run(argv, **kw) if argv[0] == "git" else process.reply(stream)

    r = tp.run_query("q", _catalog(tmp_path), tp.ProbeConfig(), runner=runner, source_env={"PATH": "/usr/bin:/bin"})
    assert r["cost_usd"] == want
    assert r["num_turns"] == 1 and r["result_subtype"] == "success"
