# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Replay a completion requirement against saved task outcomes, without reading solver replies."""

from __future__ import annotations

from collections.abc import Iterable, Set
from dataclasses import dataclass
from typing import Any

from dokimi.harnesses.runner import is_errored
from dokimi.measure import row_metrics
from dokimi.report import fmt


@dataclass
class Verdicts:
    """Counts for one harness and one observed terminal reason."""

    passed: int = 0
    failed: int = 0
    ungraded: int = 0


@dataclass(frozen=True)
class CompletionReplay:
    """Partition the harness's original passes by a hypothetical requirement."""

    kept: int
    lost: int
    unknown: int


def _reason(metrics: dict[str, Any]) -> str | None:
    if metrics.get("solver_timeout"):
        return "solver_timeout"
    value = metrics.get("terminal_reason")
    return value if isinstance(value, str) and value.strip() else None


def completion_counts(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str | None, Verdicts]]:
    """Group task_runs results by harness and ending. Dry runs have no observations."""
    groups: dict[str, dict[str | None, Verdicts]] = {}
    for row in rows:
        metrics = row_metrics(row)
        if metrics.get("dry_run"):
            continue
        group = groups.setdefault(row["harness"], {})
        counts = group.setdefault(_reason(metrics), Verdicts())
        if is_errored(row) or not isinstance(row.get("passed"), bool):
            counts.ungraded += 1
        elif row["passed"]:
            counts.passed += 1
        else:
            counts.failed += 1
    return groups


def replay_completion(counts: dict[str | None, Verdicts], *, accepted: Set[str]) -> CompletionReplay:
    """How many passes of one harness would survive an extra gate on its recorded ending?"""
    kept = lost = unknown = 0
    for reason, verdicts in counts.items():
        if reason is None:
            unknown += verdicts.passed
        elif reason in accepted:
            kept += verdicts.passed
        else:
            lost += verdicts.passed
    return CompletionReplay(kept, lost, unknown)


def completion_section(rows: list[dict[str, Any]]) -> list[str]:
    """Show the breakdown only for harnesses reporting at least one ending."""
    lines: list[str] = []
    for harness, group in completion_counts(rows).items():
        if not any(group):
            continue
        for reason, counts in group.items():
            label = fmt.code_cell(reason) if reason is not None else "Unreported"
            lines.append(f"| {fmt.code_cell(harness)} | {label} | {counts.passed} | "
                         f"{counts.failed} | {counts.ungraded} |")
    if not lines:
        return []
    return [
        "## Solver endings and task verdicts",
        "",
        "Each row groups recorded task verdicts by how the solver stopped. "
        "A successful ending alone earns no credit. Dry runs are omitted.",
        "",
        "| Harness | Ending | Passed | Failed | Ungraded |",
        "| --- | --- | ---: | ---: | ---: |",
        *lines,
        "",
    ]
