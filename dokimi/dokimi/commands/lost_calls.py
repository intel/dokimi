# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The exit code of a judge or gap-fill leaf that saved its report after model calls were lost (docs/quickstart.md, "Exit codes").

A leaf counts what it lost (a call that raised, or a reply that did not parse after the retries) and what it kept,
and calls :func:`exit_if_lost` once its report is saved and its "saved" line printed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Sequence

from dokimi.commands.novelty_budget import exit_if_calls_failed
from dokimi.exit_codes import EXIT_FAILURE


def judge_unscored_exit(unscored: Sequence[Any], path: Path) -> None:
    """Exit 1 (a run failure) once the report at ``path`` is saved when a ``--judge`` judge left an answer unscored.

    A judge that scored none of its answers could not run (no key, an unknown model, a dead endpoint): it fails the
    run even when other measures still label every arm, and each such judge has its own line on stderr. A judge that
    scored some answers is a call lost while the run went on: one line on stderr says how many answers and the first
    error. Both exit 1 with or without ``--strict``, before its verdict."""
    dead = [m for m in unscored if m.unscored == m.asked]
    for m in dead:
        print(f"Error: {m.name} ({m.kind}) scored none of its {m.asked} answers, first error: {m.first_error}",
              file=sys.stderr)
    if dead:
        sys.exit(EXIT_FAILURE)
    exit_if_calls_failed("; ".join(m.unscored_note() for m in unscored), path)


def exit_if_lost(lost: int, kept: int, what: str, path: Path | None) -> None:
    """Exit 1 when ``lost`` calls were lost and ``kept`` gave a result, with one line on stderr.

    ``what`` ends the line (``comparison(s) failed``); ``path`` is the saved report it names, None for a report
    that was only printed."""
    if lost:
        exit_if_calls_failed(f"{lost} of {lost + kept} {what}" if kept else f"all {lost} {what}", path)


def pairwise_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` comparisons of an :class:`~dokimi.eval.pairwise.ArmPairwiseReport`."""
    return len(report.errors), sum(len(by_q) for by_q in report.verdicts.values())


def checklist_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` points of a :class:`~dokimi.eval.checklist.ChecklistReport`: a point with no usable reply is lost."""
    points = sum(len(vs) for by_arm in report.verdicts.values() for vs in by_arm.values())
    lost = sum(row["unparsed"] for row in report.summary()["arms"].values())
    return lost, points - lost


def wording_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` pairs of a :class:`~dokimi.eval.judge_wording.WordingReport`, over all its conditions."""
    return (sum(len(r.errors) for r in report.reports.values()),
            sum(len(r.scored) for r in report.reports.values()))
