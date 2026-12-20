# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The paired task effect of one helper against another: an edited skill against its original.

AC-J02-005 of docs/user-journeys/journeys.md; the fields are described in docs/coding-harnesses.md,
"Compare an edited skill with its original".
"""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import mean
from typing import Any

from dokimi.eval.stats import mean_ci

from .scoring import has_repeat_identity

#: The share of planned (task, repeat) cells scored on both sides below which no outcome is read; Usage's floor.
MIN_PAIRED_COVERAGE = 0.7
#: An interval needs two tasks: the tasks are the unit, repeats of one task are not independent.
MIN_PAIRED_TASKS = 2


def variant_effects(rows: list[dict[str, Any]], pairs: tuple[tuple[str, str], ...],
                    repeats: int) -> list[dict[str, Any]]:
    """One comparison per ``(treated, reference)`` pair and agent route, on the cells both arms scored."""
    routes = sorted({(row["agent"], row["model"]) for row in rows})
    return [_compare(rows, treated, reference, agent, model, repeats)
            for treated, reference in pairs for agent, model in routes]


def task_outcome(ci95: list[float] | None, coverage: float) -> str:
    """``improved`` or ``regressed`` only when the interval excludes 0 on enough paired cells; NaN reads as no evidence."""
    if not coverage >= MIN_PAIRED_COVERAGE or ci95 is None or not all(math.isfinite(end) for end in ci95):
        return "inconclusive"
    low, high = ci95
    if low > 0:
        return "improved"
    if high < 0:
        return "regressed"
    return "no_change"


def _compare(rows: list[dict[str, Any]], treated: str, reference: str, agent: str, model: str,
             repeats: int) -> dict[str, Any]:
    route = [row for row in rows if row["agent"] == agent and row["model"] == model]
    before, after = _credits(route, reference), _credits(route, treated)
    by_task: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for task, repeat in sorted(before.keys() & after.keys()):
        by_task[task].append((before[task, repeat], after[task, repeat]))
    # Unrounded: a rounded effect or interval end can move the interval across 0 (#2183 review).
    deltas = [mean(b - a for a, b in cells) for cells in by_task.values()]
    per_task = [{"task": task, "pairs": len(cells), "effect": round(delta, 4)}
                for (task, cells), delta in zip(by_task.items(), deltas, strict=True)]  # mutation-ok[flip-bool]: deltas is built from by_task
    tasks = len({row["task"] for row in route})
    planned = tasks * repeats
    paired = sum(len(cells) for cells in by_task.values())
    coverage = paired / planned if planned else 0.0
    ci95 = interval = None
    effect = mean(deltas) if deltas else None
    if len(deltas) >= MIN_PAIRED_TASKS:
        ci = mean_ci(deltas, ndigits=None, bounds=(-1.0, 1.0))
        effect, ci95, interval = ci["mean"], [ci["lo"], ci["hi"]], ci["method"]
    cells = [cell for task_cells in by_task.values() for cell in task_cells]
    return {
        "treated": treated, "reference": reference, "agent": agent, "model": model,
        "tasks": tasks, "paired_tasks": len(per_task),
        "paired_sessions": paired, "planned_sessions": planned, "coverage": round(coverage, 4),
        "reference_credit": round(mean(a for a, _ in cells), 4) if cells else None,
        "treated_credit": round(mean(b for _, b in cells), 4) if cells else None,
        "effect": effect, "ci95": ci95, "interval": interval,
        "outcome": task_outcome(ci95, coverage), "per_task": per_task,
    }


def _credits(rows: list[dict[str, Any]], arm: str) -> dict[tuple[str, int], float]:
    """The rubric credit (checker points / 100) of each scored (task, repeat) cell of one arm."""
    return {(row["task"], row["repeat"]): row["points"] / 100 for row in rows
            if row["arm"] == arm and row["verdict"] in ("PASS", "FAIL") and row["points"] is not None
            and has_repeat_identity(row)}
