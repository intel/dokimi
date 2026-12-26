# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The counts Tango's score interval takes for a row of pass/fail values or of pass rates over runs (#2118), or of shares.

A row whose every value is 0 or 1 takes Tango's score interval on its gained and lost pairs
(:func:`~dokimi.eval.paired_proportion.pass_fail_counts`, ``tango_score``, #2045). A ``repo compare`` gate row of
several runs a task holds pass rates (``k / r``: 0, 1/3, 2/3 or 1 over 3 runs), and the sign-flip inversion falls
short on it when few tasks change: 90.1% at 12 tasks near a pass rate of 0.9 over 3 runs, 92.0% over 5 (#2118).
:func:`score_counts` gives it Tango's interval too (``tango_score_clustered``), on the run pairs a task's rates imply
with the runs independent given them: ``gained = r * sum(t * (1 - b))`` and ``lost = r * sum(b * (1 - t))`` over
``n * r`` run pairs, each divided by the design effect, the sample variance of the mean task delta over the
variance of the run pairs' mean delta, floored at 1. The variance the interval uses is so the larger of the
two: the tasks' own spread, or the run pairs' where the tasks agree more than independent runs would.

``r`` is the caller's: the fewest runs behind any value of the row (:func:`fewest_runs`). A task of more runs is read at ``r``, which
only widens the interval where the design effect is 1 and changes nothing above it; so one task of fewer runs sets ``r`` for every task (twelve tasks at 0.4 to 0.8 over 5 runs
and one at 0.5 to 1.0: [0.229, 0.562], and [0.100, 0.645] when that last task has 2 runs). On 2,000 datasets a cell
(seeds 1000..2999; 8, 12, 20 and 30 tasks, a pass rate of 0.1, 0.5 and 0.9, 2, 3 and 5 runs a task and arm, the
treatment +1 on the logit and no effect) it covers the true delta in at least 96.0% of every cell, where the
inversion covers 90.1% at its worst and falls short of 94.03% in 10 of the 36 cells with an effect; its mean width
is from 2% narrower to 36% wider than the inversion's (#2118). A row of values that are no pass rates (a score, a cost)
or whose runs are not known (an arms row) keeps the inversion.

:func:`share_counts` counts no runs: each unit is one pair, whatever number of answers, points or turns its share
averages, since those can move together. It serves the checklist, coverage and tool-factor deltas and an
``arms run --reps`` comparison scored 0 or 1 (#2312, #2313).

This module imports :mod:`dokimi.eval.paired_proportion` only, so :mod:`dokimi.eval.sign_flip` can take it.
Standard library only.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from dokimi.eval.paired_proportion import METHOD as TANGO_METHOD
from dokimi.eval.paired_proportion import pass_fail_counts

#: The method of a row of rates or shares whose interval is Tango's on :func:`score_counts` or :func:`share_counts`:
#: ``delta.method`` of a ``repo compare`` gate row, ``ci_method`` of an ``arms run --reps`` comparison.
METHOD = "tango_score_clustered"

#: The methods whose interval is Tango's score interval, not the sign-flip test's inversion: ``p`` and the verdict
#: stay the sign-flip test's.
SCORE_METHODS = (TANGO_METHOD, METHOD)


def fewest_runs(pairs: Sequence[Mapping[str, Any]]) -> int | None:
    """The fewest cells behind a value of ``repo compare`` pairs (``n_baseline``, ``n_treatment``), for a gate row,
    whose values are pass rates over them; ``None`` when a pair does not count its cells."""
    if not all("n_baseline" in p and "n_treatment" in p for p in pairs):
        return None
    return min((min(p["n_baseline"], p["n_treatment"]) for p in pairs), default=None)


def score_counts(treatment: Sequence[float], baseline: Sequence[float],
                 runs: int | None = None) -> tuple[float, float, float, str] | None:
    """``(gained, lost, n, method)`` for Tango's interval of the row, or ``None`` when it keeps the inversion.

    Every value 0 or 1: the pairs gained and lost of the ``n`` pairs, ``tango_score``. Pass rates in [0, 1] over at
    least ``runs`` runs each, ``runs`` 2 or more, from 2 tasks on with one changed: the design-effect counts of the
    module docstring, ``tango_score_clustered``. Any other row: ``None``."""
    pass_fail = pass_fail_counts(treatment, baseline)
    if pass_fail is not None:
        return (*pass_fail, len(treatment), TANGO_METHOD)
    rows = list(zip(treatment, baseline, strict=True))
    n = len(rows)
    if runs is None or runs < 2 or n < 2 or all(t == b for t, b in rows):
        return None
    pairs = n * runs
    gained = runs * math.fsum(t * (1 - b) for t, b in rows)
    lost = runs * math.fsum(b * (1 - t) for t, b in rows)
    deltas = [t - b for t, b in rows]
    mean = math.fsum(deltas) / n
    var_tasks = math.fsum((d - mean) ** 2 for d in deltas) / (n - 1) / n
    # positive: a changed pair off the 0/1 corners leaves (gained + lost) / pairs above its square
    var_pairs = ((gained + lost) / pairs - ((gained - lost) / pairs) ** 2) / pairs
    deff = max(1.0, var_tasks / var_pairs)
    return gained / deff, lost / deff, max(pairs / deff, 1.0), METHOD


def share_counts(treatment: Sequence[float], baseline: Sequence[float]) -> tuple[float, float, float, str]:
    """``(gained, lost, n, method)`` for Tango's interval of pairs of shares in [0, 1], each unit one pair.

    A unit's difference ``d`` is ``max(d, 0)`` of a pair gained and ``max(-d, 0)`` of a pair lost. As ``d * d <= |d|``,
    the differences then vary at most as much as the pairs counted, however the answers behind a share depend on each
    other. Every value 0 or 1 gives the pairs gained and lost, ``tango_score``; any other row ``tango_score_clustered``.
    """
    deltas = [t - b for t, b in zip(treatment, baseline, strict=True)]
    method = METHOD if pass_fail_counts(treatment, baseline) is None else TANGO_METHOD
    return math.fsum(max(d, 0.0) for d in deltas), math.fsum(max(-d, 0.0) for d in deltas), len(deltas), method
