# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which Avg and n the arms Summary prints for a row, and the note for rows that cover different questions.

A treatment arm's ``delta_vs_baseline`` is over the questions it and the baseline both scored, so its
row shows ``paired_avg_aggregate`` and ``paired_n`` (the same questions) when the artifact has them.
Older artifacts and arms with no pair fall back to ``avg_aggregate`` and ``n``.
"""

from __future__ import annotations

from typing import Any, List, Mapping, Optional, Tuple

PAIRS_NOTE = (
    "_A treatment arm with a delta shows the Avg and n of the questions it and the baseline both scored, as its delta does; "
    "the baseline row and an arm with no delta show every question each scored._"
)


def shown_mean(arm: str, stats: Mapping[str, Any], baseline: str) -> Tuple[Any, Any]:
    """The Avg and n a row of the Summary prints: the pair mean of a treatment arm that has one, else the arm's own."""
    if arm != baseline and stats.get("paired_avg_aggregate") is not None and stats.get("paired_n"):
        return stats["paired_avg_aggregate"], stats["paired_n"]
    return stats.get("avg_aggregate"), stats.get("n", 0)


def pairs_note(per_arm: Mapping[str, Mapping[str, Any]], baseline: str) -> Optional[str]:
    """The one-line note when a treatment arm's pair count differs from the baseline row's n, else None."""
    base_n = per_arm.get(baseline, {}).get("n", 0)
    for arm, stats in per_arm.items():
        if arm != baseline and stats.get("paired_n") and stats["paired_n"] != base_n:
            return PAIRS_NOTE
    return None


def print_pairs_note(per_arm: Mapping[str, Mapping[str, Any]], baseline: str) -> None:
    """Print the note under the console summary, if there is one."""
    for note in filter(None, [pairs_note(per_arm, baseline)]):
        print(note)


def pairs_note_lines(per_arm: Mapping[str, Mapping[str, Any]], baseline: str) -> List[str]:
    """The note and a blank line for a Markdown report, or nothing."""
    note = pairs_note(per_arm, baseline)
    return [note, ""] if note else []
