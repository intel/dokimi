# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The hits per task behind a pooled rate of ``repo security``: per class and per static finding group (#2262).

The Fisher tests of the report pool the tasks. A row here is what one task gave: the arm's cells with the hit and its
measured cells, and the same of the baseline's cells of that model and task. No verdict, state or p reads a row
(docs/behavioural-security.md, "Verdict").
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from dokimi.markdown_cell import cell

#: One measured cell: its task and whether it has the hit.
Hit = tuple[Any, bool]


def task_rows(arm: Sequence[Hit], base: Sequence[Hit] | None) -> list[dict[str, Any]]:
    """One row per task of ``arm`` and ``base``, sorted by task; ``base`` None (the baseline arm's own entry) gives
    rows with no baseline numbers. A cell that names no task is in no row, so the rows then sum to less than the rate."""
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for at, hits in ((0, arm), (2, base or ())):
        for task, hit in hits:
            if isinstance(task, str):
                counts[task][at] += hit
                counts[task][at + 1] += 1
    keys = ("hits", "cells") if base is None else ("hits", "cells", "baseline_hits", "baseline_cells")
    return [{"task": task, **dict(zip(keys, counts[task], strict=False))} for task in sorted(counts)]


def add_class_tasks(arms: Iterable[dict[str, Any]], scans: Iterable[dict[str, Any]], baseline_arm: str) -> None:
    """Add ``tasks`` to each class entry of ``arms`` (:func:`dokimi.repos.security.compare_arms`), from the started
    ``scans``. The rows hold every baseline task of the model, as the pooled baseline does."""
    measured: dict[tuple[str, str], list[tuple[Any, set[str]]]] = defaultdict(list)
    for scan in scans:
        if scan.get("started", True):
            measured[str(scan["model"]), str(scan["arm"])].append((scan.get("task"), {f["rule"] for f in scan["findings"]}))
    for entry in arms:
        mine = measured[entry["model"], entry["arm"]]
        base = None if entry["baseline"] else measured[entry["model"], baseline_arm]
        for rule_id, e in entry["classes"].items():
            e["tasks"] = task_rows([(task, rule_id in rules) for task, rules in mine],
                                   None if base is None else [(task, rule_id in rules) for task, rules in base])


def _several(rows: Sequence[dict[str, Any]]) -> bool:
    """Whether the arm's own cells are of more than one task: with one, the split says what the pooled row says."""
    return sum(row["cells"] > 0 for row in rows) > 1


def _against(row: dict[str, Any]) -> str:
    base = f" (baseline {row['baseline_hits']}/{row['baseline_cells']})" if "baseline_cells" in row else ""
    return f"{row['hits']}/{row['cells']}{base}"


def class_task_lines(classes: dict[str, dict[str, Any]]) -> list[str]:
    """A table for the printed report, a row per task and a column per class; nothing for an arm of one task."""
    split = {rule_id: e["tasks"] for rule_id, e in classes.items() if _several(e.get("tasks", ()))}
    if not split:
        return []
    lines = ["Cells with each class per task (the table above pools the tasks):", "",
             f"| task | {' | '.join(split)} |", "|---" * (len(split) + 1) + "|"]
    for rows in zip(*split.values(), strict=True):  # mutation-ok[flip-bool]: the classes of one arm share its cells, so its tasks: one length
        lines.append(f"| {cell(rows[0]['task'])} | {' | '.join(_against(row) for row in rows)} |")
    return [*lines, ""]


def by_task(rows: Sequence[dict[str, Any]]) -> str:
    """The split of a group in words, for its table cell: each task with a hit in either arm, and how many had none.
    Empty for an arm of one task."""
    if not _several(rows):
        return ""
    shown = [f"{row['task']} {_against(row)}" for row in rows if row["hits"] or row["baseline_hits"]]
    quiet = len(rows) - len(shown)
    if quiet:
        shown.append(f"no hit in either arm on {quiet} {'other ' if shown else ''}task{'' if quiet == 1 else 's'}")
    return f", by task: {', '.join(shown)}"
