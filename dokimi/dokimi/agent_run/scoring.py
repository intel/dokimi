# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""AI-Ready v1.5 Usage, stability and false-success aggregation."""

from __future__ import annotations

from collections import defaultdict
from statistics import mean
from typing import Any

from dokimi.eval.binary_stats import wilson_interval

GROUP_WEIGHTS = {"Discover": 10, "Install": 15, "Core": 35, "Integrate": 15, "Diagnose": 15, "Upgrade": 10}
PROCESS_POINTS = {"friction": 12, "speed": 10, "efficiency": 10, "recovery": 8, "docs": 10}


def usage_summary(sessions: list[dict[str, Any]], repeats: int, *, pilot: bool = False) -> list[dict[str, Any]]:
    cells: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in sessions:
        cells[row["agent"], row["model"], row.get("arm", "base")].append(row)
    return [_summarize(agent, model, arm, rows, repeats, pilot) for (agent, model, arm), rows in sorted(cells.items())]


def _summarize(agent: str, model: str, arm: str, rows: list[dict[str, Any]], repeats: int, pilot: bool) -> dict[str, Any]:
    tasks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        task_rows = tasks[row["task"]]
        if pilot or has_repeat_identity(row):
            task_rows.append(row)
    groups: dict[str, list[float]] = defaultdict(list)
    stable = 0
    for task_rows in tasks.values():
        scored = [row for row in task_rows if row["verdict"] in {"PASS", "FAIL"}]
        scores = [_session_credit(row, pilot) for row in scored if pilot or row["points"] is not None]
        if scores:
            groups[scored[0]["group"]].append(mean(scores))
        stable += _passing_repeats(scored) == set(range(1, repeats + 1))
    measured = [row for task_rows in tasks.values() for row in task_rows]
    return _usage_record(agent, model, arm, measured, groups, stable, len(tasks), repeats, pilot)


def has_repeat_identity(row: dict[str, Any]) -> bool:
    return row.get("repeat_identity") != "ambiguous"


def _passing_repeats(scored: list[dict[str, Any]]) -> set[int]:
    return {row.get("repeat", 1) for row in scored if row["verdict"] == "PASS" and has_repeat_identity(row)}


def _usage_record(agent: str, model: str, arm: str, rows: list[dict[str, Any]], groups: dict[str, list[float]],
                  stable: int, tasks: int, repeats: int, pilot: bool) -> dict[str, Any]:
    successes = sum(row["verdict"] == "PASS" for row in rows)
    failures = sum(row["verdict"] == "FAIL" for row in rows)
    planned = tasks * repeats
    coverage = (successes + failures) / planned
    rubric_coverage = sum(row["points"] is not None for row in rows) / planned
    claimed = [row for row in rows if row["claimed"] and row["verdict"] in {"PASS", "FAIL"}]
    false_successes = sum(row["verdict"] == "FAIL" for row in claimed)
    return {
        "agent": agent, "model": model, "arm": arm, "usage": _weighted(groups, rubric_coverage, pilot),
        "passes": successes, "fails": failures, "planned": planned, "coverage": coverage, "rubric_coverage": rubric_coverage,
        "pass_rate_ci95": list(wilson_interval(successes, successes + failures)),
        "stable_tasks": stable, "tasks": tasks, "repeats": repeats,
        "claimed": len(claimed), "false_successes": false_successes,
        "false_success_rate": false_successes / len(claimed) if claimed else None,
    }


def _session_credit(row: dict[str, Any], pilot: bool) -> float:
    if pilot:
        return float(row["verdict"] == "PASS")
    return row["points"] / 100


def _weighted(groups: dict[str, list[float]], coverage: float, pilot: bool) -> float | None:
    if not groups or (not pilot and coverage < 0.7):
        return None
    return 10 * sum(GROUP_WEIGHTS[g] * mean(values) for g, values in groups.items()) / sum(GROUP_WEIGHTS[g] for g in groups)
