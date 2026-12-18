# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""How small an effect a ``repo compare`` row can find: ``mde``, an uncorrected t-based planning estimate, and the
lowest ``p_holm`` Holm's family leaves a gate or score row (:mod:`.compare`)."""

from __future__ import annotations

import math

from scipy import stats as sp_stats

from dokimi.eval.sign_flip import ALPHA, min_sign_flip_p
from dokimi.eval.stats import correct_family, reachable_pvals

#: The power ``mde`` is sized for, at :data:`~dokimi.eval.sign_flip.ALPHA`, the level the notes read p at.
POWER = 0.80


def min_detectable(sd: float, n: int) -> float:
    """An approximate, uncorrected t-based estimate of the mean delta a two-sided one-sample t test at :data:`ALPHA`
    detects with :data:`POWER` over ``n`` tasks of spread ``sd``, a planning figure: not the power of the sign-flip
    test nor of the Holm-corrected decision. The quantiles are t at ``n - 1`` degrees of freedom, those of the
    planning figure: a row's interval inverts the sign-flip test, or is Tango's on 0/1 values, and has no t quantiles (:mod:`dokimi.eval.sign_flip`).
    The arithmetic is on Python floats: a spread whose product leaves the float range gives ``inf``, no warning; no task (``n == 0``) gives ``nan``."""
    if n == 0:
        return math.nan
    df = n - 1
    quantiles = float(sp_stats.t.ppf(1 - ALPHA / 2, df)) + float(sp_stats.t.ppf(POWER, df))
    return quantiles * float(sd) / math.sqrt(n)


def holm_family(pvals: list[float | None], changed: list[int]) -> list[float | None]:
    """The p of Holm's family: ``pvals`` less a row whose ``changed`` tasks cannot give p < :data:`ALPHA`, as
    ``None``, since such a row can never reject and so stays out of the multiplier."""
    return reachable_pvals(pvals, changed)


def holm_floor(pvals: list[float | None], changed: list[int], i: int) -> tuple[float | None, bool | None]:
    """Holm's p of row ``i`` of the family :func:`holm_family` with its p put at the floor of its ``changed[i]``
    tasks, the lowest it can go, and the others as observed; and whether that p is below :data:`ALPHA`. Where it
    is not, no effect can be. A row under the floor rule is out of the family: ``(None, None)``."""
    family = holm_family(pvals, changed)
    if family[i] is None:
        return None, None
    return correct_family([*family[:i], min_sign_flip_p(changed[i]), *family[i + 1:]])[i]
