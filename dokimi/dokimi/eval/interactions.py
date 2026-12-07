# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Factorial (2x2) interaction contrasts between arms.

Built on the paired-delta helpers of :mod:`dokimi.eval.stats`, which does
not import this module back. Each contrast gets the arms' test: the two-sided
sign-flip test on the per-question contrast ``AB - A - B + baseline``, its
inverted 95% interval (uncorrected) and the floor rule, with the sign-flip p
corrected across the contrasts as a family of its own. The test assumes the
contrast symmetric about 0 when there is no interaction, a weaker assumption
than a t test's normality; independent noise in the four cells gives it if
the four are also identically distributed (sufficient, not necessary). Only
under that assumption is its level 5%: a skewed contrast of mean 0 is rejected more often (7 to 10% for
``Exp(1) - 1`` at 10 to 20 pairs).

Public API
----------
detect_factorial_cells(arms)
    Find ``(a, b, a+b)`` triples among arm names, per ``CombinedTreatment``.
interaction_test(evaluations, ...)
    Properly paired 2x2 interaction contrast ``AB - A - B + baseline``.
interaction_significance(evaluations, arms, baseline_arm, ...)
    Every detected cell tested, with correction across the interaction family.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from dokimi.records import RecordLike, records
from dokimi.eval.stats import (
    apply_correction,
    describe_deltas,
    finalize_result,
    paired_differences,
)
from dokimi.eval.sign_flip import pair_magnitudes
from dokimi.treatments.specs import split_combined_name


def detect_factorial_cells(arms: Sequence[str]) -> List[Tuple[str, str, str]]:
    """Find ``(arm_a, arm_b, combined_arm)`` triples among ``arms``.

    ``CombinedTreatment`` names itself by joining its sub-treatment names with
    ``"+"``, so ``"docs+skill:my-skill"`` is recognised as the both-factors cell
    whenever ``"docs"`` and ``"skill:my-skill"`` are also present as standalone
    arms. Only two-factor combinations are returned.

    The split is chosen by membership, not by counting separators: arm names may
    legitimately contain ``"+"`` themselves (``skill:c++-guide``), and a plain
    ``arm.split("+")`` with a ``len(parts) == 2`` guard yields four parts for
    ``docs+skill:c++-guide`` and silently reports no interaction at all. Where
    more than one split point matches, the leftmost wins — deterministic, and
    such a name would be ambiguous to a human reader too.
    """
    present = set(arms)
    cells: List[Tuple[str, str, str]] = []
    for arm in arms:
        split = split_combined_name(arm, present)
        if split is not None:
            cells.append((split[0], split[1], arm))
    return cells


def _interaction_contrast(
    evaluations: Iterable[RecordLike],
    *,
    arm_a: str,
    arm_b: str,
    combined_arm: str,
    baseline_arm: str,
    confidence: float,
    seed: int,
) -> Optional[Dict[str, Any]]:
    """Unrounded interaction result, or ``None`` when too few complete rows.

    The fields of :func:`dokimi.eval.stats.describe_deltas` on the per-question
    contrasts (sign-flip ``p``, its inverted interval, ``n_changed``,
    ``significant``), plus the per-arm deltas. Left unrounded so
    :func:`interaction_significance` can correct ``p`` across the family before
    display rounding; see :func:`dokimi.eval.stats.adjust_pvalues`.
    """
    rows: List[Tuple[float, float, float, float]] = []
    for ev in records(evaluations, source="evaluations", kind="evaluations"):
        vals = [ev.score(name) for name in (combined_arm, arm_a, arm_b, baseline_arm)]
        ab, a, b, base = vals
        if ab is not None and a is not None and b is not None and base is not None:
            rows.append((float(ab), float(a), float(b), float(base)))

    if len(rows) < 2:
        return None

    col_ab = [ab for ab, _, _, _ in rows]
    col_a = [a for _, a, _, _ in rows]
    col_b = [b for _, _, b, _ in rows]
    bases = [base for _, _, _, base in rows]
    diffs_a = paired_differences(col_a, bases)
    diffs_b = paired_differences(col_b, bases)
    diffs_ab = paired_differences(col_ab, bases)
    contrasts: List[float] = []
    magnitudes = [max(abs(x) for x in row) for row in rows]  # float noise of the contrast follows the largest score
    for row in rows:
        ab, a, b, base = row
        contrast = ab - a - b + base
        finite_row = all(math.isfinite(x) for x in row)
        if not math.isfinite(contrast) and finite_row:
            # a step of the sum may overflow while the contrast fits: sum the exact quarters without rounding a partial
            # sum; a non-finite score keeps the plain sum, as fsum raises ValueError on opposite infinities
            contrast = 4 * math.fsum((ab / 4, -a / 4, -b / 4, base / 4))
        if not math.isfinite(contrast) and finite_row:
            raise OverflowError("deltas too large: a contrast of the four scores leaves the float range")
        contrasts.append(contrast)
    res = describe_deltas(contrasts, confidence=confidence, seed=seed, magnitudes=magnitudes)
    delta_a = _arm_delta(diffs_a, confidence, seed, pair_magnitudes(col_a, bases))
    delta_b = _arm_delta(diffs_b, confidence, seed, pair_magnitudes(col_b, bases))
    if math.isfinite(delta_a) and math.isfinite(delta_b) and not math.isfinite(delta_a + delta_b):  # the row's additive expectation would print as inf next to a computed p
        raise OverflowError("deltas too large: the sum of the two arm deltas leaves the float range")
    res.update(
        {
            "arm_a": arm_a,
            "arm_b": arm_b,
            "combined_arm": combined_arm,
            "baseline_arm": baseline_arm,
            "delta_a": delta_a,
            "delta_b": delta_b,
            "delta_combined": _arm_delta(diffs_ab, confidence, seed, pair_magnitudes(col_ab, bases)),
            "interaction": res["delta_mean"],
            # the sum of the two printed deltas, so the row adds up; round() only drops float noise
            "additive_expectation": round(delta_a + delta_b, 12) + 0.0,
        }
    )
    return res


def _arm_delta(deltas: List[float], confidence: float, seed: int, magnitudes: List[float]) -> float:
    """The ``delta_mean`` the arms table prints for these deltas: rounded and held inside their own interval."""
    return describe_deltas(deltas, confidence=confidence, seed=seed, magnitudes=magnitudes)["delta_mean"]


def interaction_test(
    evaluations: Iterable[RecordLike],
    *,
    arm_a: str,
    arm_b: str,
    combined_arm: str,
    baseline_arm: str,
    confidence: float = 0.95,
    seed: int = 0,
) -> Optional[Dict[str, Any]]:
    """Paired 2x2 interaction contrast for two treatments and their combination.

    The per-question contrast is ``AB - A - B + baseline``, i.e. how much the
    combined arm beats (or trails) the sum of the two individual gains. It is
    algebraically identical to ``combined_delta - (delta_a + delta_b)`` but is
    computed *within* a question against a single shared baseline, so it is a
    real paired quantity rather than a difference of separately-estimated
    means. A negative value means the treatments interfere; positive means they
    reinforce.

    The test is the two-sided sign-flip test on those contrasts, and the 95%
    interval inverts it, so it excludes 0 exactly when ``p < 0.05``. It assumes
    the contrast symmetric about 0 under no interaction, and its level is 5%
    only then (module docstring). ``significant`` is ``None`` with no p or under
    the floor rule (:func:`dokimi.eval.stats.describe_deltas`). The tie width of
    a contrast is ``EPS`` times the largest of its four scores when that is
    below 1, and each arm delta ties by the larger score of its pair.

    Only questions where all four arms produced a score contribute. Returns
    ``None`` if fewer than two such questions exist.

    One cell in isolation carries no multiplicity, so no adjusted keys are
    reported. Use :func:`interaction_significance` when a run has several cells.
    """
    res = _interaction_contrast(
        evaluations,
        arm_a=arm_a,
        arm_b=arm_b,
        combined_arm=combined_arm,
        baseline_arm=baseline_arm,
        confidence=confidence,
        seed=seed,
    )
    if res is None:
        return None
    res.pop("p_adjusted", None)
    res.pop("significant_adjusted", None)
    return finalize_result(res)


def interaction_significance(
    evaluations: Iterable[RecordLike],
    arms: Sequence[str],
    baseline_arm: str,
    *,
    correction: str = "holm",
    confidence: float = 0.95,
    seed: int = 0,
) -> List[Dict[str, Any]]:
    """Test every factorial cell in ``arms``, corrected across the cells.

    The interaction contrasts form their own hypothesis family, separate from
    the arm-vs-baseline family: a run with three combined arms tests three
    interaction nulls, and reporting all three uncorrected next to a corrected
    arms table applies one standard to some claims and none to others. Pooling
    the two families instead would inflate the multiplier on both, since the
    contrasts answer a different question than the main effects.

    Each contrast's sign-flip ``p`` is corrected (``p_adjusted``,
    ``significant_adjusted``, :func:`dokimi.eval.stats.apply_correction`); a
    contrast under the floor rule counts in ``family_size`` but stays out of the
    multiplier, with ``p_adjusted`` and ``significant_adjusted`` ``None``. The
    interval is uncorrected.
    """
    evaluations = records(evaluations, source="evaluations", kind="evaluations")
    results: List[Dict[str, Any]] = []
    for arm_a, arm_b, combined in detect_factorial_cells(arms):
        res = _interaction_contrast(
            evaluations,
            arm_a=arm_a,
            arm_b=arm_b,
            combined_arm=combined,
            baseline_arm=baseline_arm,
            confidence=confidence,
            seed=seed,
        )
        if res is not None:
            results.append(res)

    apply_correction(results, correction=correction, label="interactions")
    for res in results:
        finalize_result(res)
    return results
