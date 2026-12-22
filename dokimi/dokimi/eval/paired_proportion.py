# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tango's score interval for a paired pass/fail delta, and the check that a row is pass/fail.

:func:`paired_delta_interval` is the ``ci_lo``/``ci_hi`` of :func:`dokimi.eval.binary_stats.mcnemar_test` (#1983),
and the interval of a sign-flip row whose every value is 0 or 1 (:func:`pass_fail_counts`,
:func:`dokimi.eval.sign_flip.sign_flip_row`, #2045). It lives apart from :mod:`dokimi.eval.binary_stats`, which
imports :mod:`dokimi.eval.stats`, so that the sign-flip rows can take it without an import cycle. Standard library only.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from statistics import NormalDist

#: ``ci_method`` of an arms row and ``delta.method`` of a ``repo compare`` row whose interval is
#: :func:`paired_delta_interval`.
METHOD = "tango_score"

#: Distance kept from the delta's ends of -1 and 1, where the score statistic's variance is 0.
_DELTA_EDGE = 1e-12


def pass_fail_counts(treatment: Sequence[float], baseline: Sequence[float]) -> tuple[int, int] | None:
    """``(gained, lost)``: the pairs that went 0 -> 1 and 1 -> 0, when every value is 0 or 1; else ``None``.

    A row of other values is not pass/fail, even when its deltas are -1, 0 and +1 (scores 3 and 4), or its values
    lie in [0, 1] (a task's pass rate over 3 runs is 0, 1/3, 2/3 or 1)."""
    if not all(v in (0.0, 1.0) for v in (*treatment, *baseline)):
        return None
    pairs = list(zip(treatment, baseline, strict=True))
    return sum(t > b for t, b in pairs), sum(t < b for t, b in pairs)


def _tango_statistic(d: float, gained: float, lost: float, n: float) -> float:
    """Tango's continuity-corrected score statistic for ``p10 - p01 = d``; it decreases in ``d``."""
    b, c = gained, lost
    a2 = 2 * n
    bq = -b - c + (2 * n - b + c) * d
    cq = -c * d * (1 - d)
    # The restricted maximum-likelihood estimate of p01 under the candidate delta.
    q = (-bq + math.sqrt(max(bq * bq - 4 * a2 * cq, 0.0))) / (2 * a2)
    var = n * (2 * q + d * (1 - d))
    dev = b - c - n * d
    dev_cc = math.copysign(max(abs(dev) - 0.5, 0.0), dev)
    return dev_cc / math.sqrt(var)


def _root(f: Callable[[float], float], target: float, lo: float, hi: float) -> float:
    """Bisection for ``f(d) = target`` on ``[lo, hi]``, ``f`` decreasing, ``f(lo) >= target >= f(hi)``."""
    for _ in range(80):  # mutation-ok[bump-int]: more halvings move no end at 4 places
        mid = (lo + hi) / 2
        if f(mid) > target:  # mutation-ok[shift-boundary]: a tie moves the end by 2**-80
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def paired_delta_interval(gained: int, lost: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Tango's (1998) score interval for the paired delta ``(gained - lost) / n``, at 4 places.

    With a continuity correction of 0.5: it covers the true paired delta in at least 95% of
    samples at 8 to 30 pairs, computed exactly over every outcome (#1588), where a percentile
    bootstrap or a t interval on the ``{-1, 0, +1}`` deltas covers 72.5% when one direction
    never occurs. Like :func:`dokimi.eval.binary_stats.mcnemar_test` it assumes independent pairs.
    Solved by bisection, so no SciPy. A 4-place end can be 0.0 where the unrounded one is not
    (:func:`paired_delta_ends`).
    """
    lo, hi = paired_delta_ends(gained, lost, n, confidence)
    return round(lo, 4), round(hi, 4)


def paired_delta_ends(gained: float, lost: float, n: float, confidence: float = 0.95) -> tuple[float, float]:
    """The ends of :func:`paired_delta_interval` before rounding, for a caller that rounds them off zero itself.
    The counts may be fractional: :func:`dokimi.eval.pass_rate_interval.score_counts` scales them (#2118)."""
    if n < 1 or gained < 0 or lost < 0 or gained + lost > n:
        raise ValueError(
            f"need n >= 1 and 0 <= gained, 0 <= lost, gained + lost <= n: got {gained}, {lost} of {n}"
        )
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    z = NormalDist().inv_cdf(0.5 + confidence / 2)
    est = (gained - lost) / n

    def stat(d: float) -> float:
        return _tango_statistic(d, gained, lost, n)

    # mutation-ok[swap-addsub]: an edge 1e-12 inside or outside -1 and 1 rounds to the same end
    lo_edge, hi_edge = -1.0 + _DELTA_EDGE, 1.0 - _DELTA_EDGE
    lo = -1.0 if stat(lo_edge) <= z else _root(stat, z, lo_edge, est)  # mutation-ok[take-branch]: -1.0 either way
    hi = 1.0 if stat(hi_edge) >= -z else _root(stat, -z, est, hi_edge)  # mutation-ok[take-branch]: 1.0 either way
    return lo, hi
