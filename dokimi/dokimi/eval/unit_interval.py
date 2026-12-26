# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The 95% interval of a mean over units (questions, skills, groups) whose values are shares, or differences of two (#2312).

A Student-t interval of such a mean (:func:`dokimi.eval.stats.mean_ci`) is zero-width when every value is equal and
too short near 0 and 1. A share in [0, 1] varies at most as much as a 0/1 value of its mean, so counting each unit as
one trial of a fractional success bounds it: :func:`share_ci`. A difference of two shares takes Tango's interval on the
counts of :func:`~dokimi.eval.pass_rate_interval.score_counts`: :func:`share_delta_ci`. Both keep each unit's equal
weight, so the printed mean lies inside. The commits of #2312 hold the simulated coverage of each site that calls them.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from dokimi.eval import proportion_ci, stats
from dokimi.eval.paired_proportion import paired_delta_ends
from dokimi.eval.pass_rate_interval import score_counts

#: ``method`` of an interval with both ends open (``None``): nothing was measured that bounds the mean.
OPEN = "none"
#: Wilson's interval of 1 unit covers a rate of 0.95 in 89% of samples, and of 3 units 0.05 in 93.75%: it is read from 5.
MIN_WILSON_UNITS = 5


def _row(values: Sequence[float], ends: tuple[float, float] | None, method: str) -> dict[str, Any]:
    """The keys of :func:`~dokimi.eval.stats.mean_ci`, at 4 places; ``ends`` ``None`` is open at both ends."""
    lo, hi = (None, None) if ends is None else (round(ends[0], 4) + 0.0, round(ends[1], 4) + 0.0)  # + 0.0: no -0.0
    mean = round(stats.mean_in_range(values), 4) if values else None
    return {"mean": mean, "lo": lo, "hi": hi, "n": len(values), "method": method}


def share_ci(values: Sequence[float], *, wilson: bool = False) -> dict[str, Any]:
    """The mean of one share in [0, 1] a unit, with its Clopper-Pearson interval over the units.

    ``wilson`` asks for Wilson's narrower interval from :data:`MIN_WILSON_UNITS` units on, for a site whose shares each
    average several answers, where it covers 95% too; on one answer a unit it does not (90.8% at 5 questions, #2312).
    ``method`` is ``clopper_pearson``, or ``wilson`` when that is asked for or without SciPy (:func:`~dokimi.eval.proportion_ci.clopper_pearson`).
    No value, or a value outside [0, 1] (no share): both ends are ``None`` and ``method`` is ``none``.
    """
    n = len(values)
    if not n or not all(0.0 <= v <= 1.0 for v in values):
        return _row(values, None, OPEN)
    if wilson and n >= MIN_WILSON_UNITS:
        return _row(values, stats.wilson(math.fsum(values) / n, n), "wilson")
    # mutation-ok[bump-int]: the quantile is only asked whether SciPy is there, and it is None without it at any degrees of freedom
    method = "wilson" if proportion_ci.student_t_ppf(0.975, 1) is None else "clopper_pearson"
    return _row(values, proportion_ci.clopper_pearson(math.fsum(values), n), method)


def share_delta_ci(treatment: Sequence[float], baseline: Sequence[float], runs: int) -> dict[str, Any]:
    """The mean of ``treatment - baseline`` over units whose two values are shares in [0, 1], with Tango's interval.

    ``runs`` is the fewest answers behind any value; the row is read at 2 or more, so a share of one answer that is
    neither 0 nor 1 (a half) still takes the interval. ``method`` is ``tango_score`` when every value is 0 or 1, else
    ``tango_score_clustered``. Under two units, or when no unit changed, both ends are ``None`` and ``method`` is
    ``none``, as a paired row whose every pair ties is open (#2045).
    """
    deltas = stats.paired_differences(treatment, baseline)
    counts = score_counts(treatment, baseline, max(2, runs)) if len(deltas) >= 2 and any(deltas) else None
    if counts is None:
        return _row(deltas, None, OPEN)
    return _row(deltas, paired_delta_ends(*counts[:3]), counts[3])
