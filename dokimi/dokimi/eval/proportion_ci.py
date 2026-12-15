# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Clopper-Pearson interval of a proportion, and the Student-t quantile beside it.

SciPy is read through :func:`dokimi.eval.stats._sp_stats` on first use, never at import, and
:data:`dokimi.eval.stats.HAS_SCIPY` is the one switch: without SciPy, or when it will not load,
the interval falls back to :func:`dokimi.eval.stats.wilson`.
"""

from __future__ import annotations

from statistics import NormalDist
from typing import Optional, Tuple

from dokimi.eval import stats


def student_t_ppf(q: float, df: float) -> Optional[float]:
    """The ``q`` quantile of Student's t with ``df`` degrees of freedom; ``None`` when SciPy is absent or will not load."""
    if not stats.HAS_SCIPY:
        return None
    try:
        return float(stats._sp_stats().t.ppf(q, df))
    except ImportError:  # find_spec sees scipy, but it does not load here (a native dependency)
        return None


def clopper_pearson(successes: float, trials: float, confidence: float = 0.95) -> Tuple[float, float]:
    """Clopper-Pearson (exact binomial) interval for ``successes`` of ``trials``; ``(0.0, 1.0)`` at 0 trials.

    The counts may be non-integer (an effective sample size), through the beta quantiles. Without
    SciPy, or when it will not load, it is :func:`dokimi.eval.stats.wilson` at the same counts,
    which covers less at small n. ``ValueError`` for ``successes`` outside ``[0, trials]`` or a
    ``confidence`` outside (0, 1).
    """
    if not 0 <= successes <= trials:
        raise ValueError(f"successes must be in [0, {trials}], got {successes}")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    if trials == 0:
        return (0.0, 1.0)
    alpha = 1.0 - confidence
    try:
        beta = stats._sp_stats().beta if stats.HAS_SCIPY else None
    except ImportError:  # find_spec sees scipy, but it does not load here (a native dependency)
        beta = None
    if beta is None:
        return stats.wilson(successes / trials, trials, NormalDist().inv_cdf(1.0 - alpha / 2))
    lo = 0.0 if successes <= 0 else float(beta.ppf(alpha / 2, successes, trials - successes + 1))
    hi = 1.0 if successes >= trials else float(beta.ppf(1.0 - alpha / 2, successes + 1, trials - successes))
    return (lo, hi)
