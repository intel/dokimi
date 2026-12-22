# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The exit code of a judge or gap-fill leaf that saved its report after model calls were lost (docs/quickstart.md, "Exit codes").

A leaf counts what it lost (a call that raised, or a reply that did not parse after the retries) and what it kept,
and calls :func:`exit_if_all_lost` once its report is saved and its "saved" line printed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Sequence

from dokimi.commands.novelty_budget import exit_if_calls_failed
from dokimi.exit_codes import EXIT_FAILURE


def scored_nothing_exit(unscored: Sequence[Any]) -> None:
    """Exit 1 (a run failure) when a ``--judge`` judge scored none of its answers.

    That is a judge that could not run (no key, an unknown model, a dead endpoint),
    not a measurement, so it fails the run even without ``--strict`` and even when
    other measures still label every arm. A judge that scored some answers only warns.
    """
    dead = [m for m in unscored if m.unscored == m.asked]
    for m in dead:
        print(f"Error: {m.name} ({m.kind}) scored none of its {m.asked} answers, first error: {m.first_error}",
              file=sys.stderr)
    if dead:
        sys.exit(EXIT_FAILURE)


def exit_if_all_lost(lost: int, kept: int, what: str, path: Path | None) -> None:
    """Exit 1 when ``lost`` calls were lost and none gave a result (``kept`` is 0), with one line on stderr.

    ``what`` ends the line (``comparison(s) failed``); ``path`` is the saved report it names."""
    if lost and not kept:
        exit_if_calls_failed(f"all {lost} {what}", path)


def checklist_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` points of a :class:`~dokimi.eval.checklist.ChecklistReport`: a point with no usable reply is lost."""
    points = sum(len(vs) for by_arm in report.verdicts.values() for vs in by_arm.values())
    lost = sum(row["unparsed"] for row in report.summary()["arms"].values())
    return lost, points - lost


def wording_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` pairs of a :class:`~dokimi.eval.judge_wording.WordingReport`, over all its conditions."""
    return (sum(len(r.errors) for r in report.reports.values()),
            sum(len(r.scored) for r in report.reports.values()))
