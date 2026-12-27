# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Small statistics helpers for evaluation rigor.

Bootstrap CIs, effect sizes, and multiple-comparison correction need no
third-party packages. The paired tests (:func:`paired_test`,
:func:`arm_significance`, and the interaction contrasts of
:mod:`dokimi.eval.interactions`) are one two-sided sign-flip test on the
per-question deltas, and their 95% interval inverts it (:mod:`dokimi.eval.sign_flip`,
NumPy only), so it excludes 0 exactly when the raw p is below :data:`ALPHA`; an arm
of 0/1 values takes Tango's interval (#2045). Only :func:`mean_ci` reads SciPy here (and
:mod:`dokimi.eval.proportion_ci` through :func:`_sp_stats`).

Public API
----------
bootstrap_ci(values, ...)
    Percentile bootstrap CI for the mean.
bootstrap_statistics(n, statistic, ...)
    Sorted statistics of the bootstrap resamples of ``range(n)``: the one resampler (integer seed).
percentile_bounds(sorted_stats, confidence)
    The lower and upper percentile values of those statistics, symmetric order statistics.
effect_label(d)
    Cohen's-d band name ("negligible" … "large").
adjust_pvalues(pvals, method)
    Holm-Bonferroni (default) or Benjamini-Hochberg adjusted p-values.
paired_vectors(evaluations, arm_a, arm_b)
    Per-question paired score vectors for two arms, complete cases only.
paired_delta(evaluations, baseline_arm, arm_name)
    Mean of ``arm - baseline`` over the complete pairs, rounded to one place (the
    arm table's delta column); ``None`` with no pairs.
paired_summary(evaluations)
    Both arms and their delta over the complete pairs, with the unpaired count.
    Called by the eval report, the report generator and the pipeline summary; the
    dashboard and the model-compare run summary average both arms over the same pairs.
mean_ci(values, ...)
    Student-t CI for the mean; bootstrap fallback. For 0-100 scores of the cross-judge
    summary, not the paired tests; a mean of shares takes :mod:`dokimi.eval.unit_interval` instead (#2312).
point_biserial(flags, totals)
    Item-analysis discrimination: correlation of one binary item against the
    respondents' total scores.
paired_test(treatment, control, ...)
    Sign-flip p + its inverted 95% interval (Tango's on 0/1 values) + Cohen's d_z on the deltas.
arm_significance(evaluations, baseline_arm, ...)
    Every non-baseline arm tested against one *shared* baseline, with
    family-wise correction of the sign-flip p across the arms.

The 2x2 interaction contrasts between arms (``detect_factorial_cells``,
``interaction_test``, ``interaction_significance``) are built on these helpers
in :mod:`dokimi.eval.interactions`; import them from there.

Everything here assumes a continuous outcome (the judge's 0–100 aggregate).
Paired **binary** outcomes — the execution-verified task track, where a cell
either passed its test suite or did not — belong in
:mod:`dokimi.eval.binary_stats`, which uses McNemar's exact test
instead.
"""

from __future__ import annotations

import importlib.util
import math
import random
import statistics
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from dokimi.eval.finite_delta import checked_delta
from dokimi.eval.pass_rate_interval import score_counts, share_counts
from dokimi.eval.sign_flip import (
    ALPHA,
    METHOD,
    min_sign_flip_p,
    pair_magnitudes,
    round_mean,
    round_off_zero,
    sign_flip_row,
    tie_widths,
    within,
)
from dokimi.records import ASK, BASELINE, CONTEXT, RecordLike, records

#: Checked without importing scipy, whose OpenBLAS starts a thread per core
#: (~18 CPU-seconds per dokimi call on a 224-core box); :func:`_sp_stats` imports it.
HAS_SCIPY = importlib.util.find_spec("scipy") is not None


def _sp_stats() -> Any:
    """``scipy.stats``, imported on first use."""
    from scipy import stats

    return stats

#: Accepted multiple-comparison corrections (see :func:`adjust_pvalues`).
CORRECTIONS = ("holm", "bh")

#: Relative spread (scaled by the mean) below which d_z is undefined: a float constant shift has sd ~ 3e-15,
#: not 0, and d_z ~ 2.8e13 ("large"). The sign-flip p needs no such guard.
ZERO_VARIANCE_REL_TOL = 1e-9


def _is_degenerate(mean: float, sd: float) -> bool:
    """True when ``sd`` is zero or indistinguishable from it at this scale."""
    return sd <= ZERO_VARIANCE_REL_TOL * max(1.0, abs(mean))


def _is_degenerate_at_scale(mean: float, sd: float, top: float) -> bool:
    """:func:`_is_degenerate` after dividing ``mean`` and ``sd`` by the power of two at or below ``top`` (exact).

    The floor of 1.0 then absorbs float noise relative to the data, not to 1: a sample of 1e-300 values that
    differ is not constant (#640).
    """
    scale = _pow2_scale([top])
    return _is_degenerate(mean / scale, sd / scale)


def _rnd(x: float, ndigits: Optional[int]) -> float:
    """``round(x, ndigits)``, or ``x`` itself when ``ndigits`` is None."""
    return x if ndigits is None else round(x, ndigits)


def bootstrap_statistics(
    n: int, statistic: Callable[[List[int]], float], *, n_resamples: int, seed: int
) -> List[float]:
    """``statistic`` of each of ``n_resamples`` bootstrap resamples of ``range(n)``, sorted ascending.

    A resample is ``n`` draws ``randrange(n)`` with replacement from ``random.Random(seed)``, in order, and
    ``statistic`` receives its indices. This is the one resampler of the eval side: :func:`bootstrap_ci` calls it
    with an integer seed, and ``--seed`` on the CLI reaches ``bootstrap_ci``.
    """
    rng = random.Random(seed)
    out = [statistic([rng.randrange(n) for _ in range(n)]) for _ in range(n_resamples)]
    out.sort()
    return out


def percentile_bounds(sorted_stats: Sequence[float], confidence: float) -> Tuple[float, float]:
    """The two-sided percentile bounds of ``sorted_stats`` (ascending resample statistics) at ``confidence``.

    Symmetric order statistics: the naive lo=int(a*B), hi=int((1-a)*B) pair leaves a different number of
    resamples outside each tail, so the low end is index ``round(a * (B - 1))`` and the high end is
    ``round((1 - a) * (B - 1))``, both counted from their own end.
    """
    b = len(sorted_stats)
    alpha = (1.0 - confidence) / 2.0
    lo_idx = max(0, int(round(alpha * (b - 1))))
    hi_idx = min(b - 1, int(round((1.0 - alpha) * (b - 1))))
    return sorted_stats[lo_idx], sorted_stats[hi_idx]


def bootstrap_ci(
    values, confidence: float = 0.95, n_resamples: int = 10_000, seed: int = 0,
    ndigits: Optional[int] = 4,
) -> dict:
    """Percentile bootstrap confidence interval for the mean of ``values``.

    Returns ``{"mean", "lo", "hi", "n"}``. Deterministic for a given ``seed``,
    so it is safe to use in tests and reproducible runs.

    This is the eval-side bootstrap, built on :func:`bootstrap_statistics`: its
    seed is an integer fed to ``random.Random(seed)``, the one ``--seed`` means on the CLI.
    Its package caller is :func:`mean_ci`, below two values or where SciPy does not load. Callers
    pass ``n_resamples`` when they need a count other than the default.

    Prefer :func:`mean_ci` on continuous data: the percentile bootstrap
    under-covers badly at the sample sizes this module targets (measured ~87.5%
    coverage of a nominal 95% interval at n=6, versus ~95.4% for the t
    interval). This function stays for discrete outcomes and as the
    SciPy-absent fallback.
    """
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1 (exclusive)")
    if n_resamples < 1:
        raise ValueError("n_resamples must be >= 1")

    vals = [float(v) for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0}
    if n == 1:
        return {"mean": _rnd(vals[0], ndigits), "lo": _rnd(vals[0], ndigits), "hi": _rnd(vals[0], ndigits), "n": 1}

    finite = all(math.isfinite(v) for v in vals)

    def resample_mean(picked: List[int]) -> float:
        mean = sum(vals[i] for i in picked) / n
        # A sum that leaves the float range is not a mean that does: https://github.com/intel/dokimi/issues/598
        return mean_in_range([vals[i] for i in picked]) if finite and not math.isfinite(mean) else mean

    means = bootstrap_statistics(n, resample_mean, n_resamples=n_resamples, seed=seed)
    lo, hi = percentile_bounds(means, confidence)
    return {
        "mean": _rnd(mean_in_range(vals), ndigits),
        "lo": _rnd(lo, ndigits),
        "hi": _rnd(hi, ndigits),
        "n": n,
        "method": "percentile_bootstrap",
    }


def mean_ci(
    values, confidence: float = 0.95, seed: int = 0, ndigits: Optional[int] = 4,
    *, bounds: Optional[Tuple[float, float]] = None, n_resamples: int = 10_000,
) -> dict:
    """Confidence interval for the mean: Student-t when SciPy is available.

    Better calibrated than the percentile bootstrap at small n, and excludes zero
    exactly when a one-sample t test rejects. The paired tests do not use it (their
    interval inverts the test of :func:`paired_test`, or is Tango's on 0/1 values); the cross-judge rows of
    0-100 scores and :mod:`dokimi.novelty.sensitivity` do. Falls back to :func:`bootstrap_ci`
    (``n_resamples``) without SciPy, and for degenerate samples the interval is the mean.
    ``bounds=(lo, hi)`` clips the interval for values that cannot leave a range (shares
    in [0, 1]); the clipped ends are rounded to ``ndigits``. ``ValueError`` when the
    clip leaves ``lo > hi``: reversed ``bounds``, or an interval wholly outside them.
    """
    ci = _mean_ci(values, confidence, seed, ndigits, n_resamples)
    if bounds is not None and ci["lo"] is not None:
        ci["lo"], ci["hi"] = max(ci["lo"], _rnd(bounds[0], ndigits)), min(ci["hi"], _rnd(bounds[1], ndigits))
        if ci["lo"] > ci["hi"]:
            raise ValueError("bounds must be (lo, hi) with lo <= hi, and the values' interval must overlap them")
    return ci


def _mean_ci(values, confidence: float, seed: int, ndigits: Optional[int], n_resamples: int) -> dict:
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1 (exclusive)")
    vals = [float(v) for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0, "method": "none"}
    if not HAS_SCIPY or n < 2:
        return bootstrap_ci(vals, confidence=confidence, n_resamples=n_resamples, seed=seed, ndigits=ndigits)

    mu = mean_in_range(vals)
    sd = _sample_sd(vals)
    if _is_degenerate_at_scale(mu, sd, max(abs(v) for v in vals)):
        # Every value identical: the interval is the point itself, and a
        # bootstrap would report the same thing after 10k pointless resamples.
        return {"mean": _rnd(mu, ndigits), "lo": _rnd(mu, ndigits), "hi": _rnd(mu, ndigits),
                "n": n, "method": "degenerate"}
    try:
        t_crit = _sp_stats().t.ppf(1.0 - (1.0 - confidence) / 2.0, n - 1)
    except ImportError:  # find_spec sees scipy, but it does not load here (a native dependency)
        return bootstrap_ci(vals, confidence=confidence, n_resamples=n_resamples, seed=seed, ndigits=ndigits)
    half = float(t_crit) * sd / (n ** 0.5)
    lo, hi = mu - half, mu + half
    if all(math.isfinite(v) for v in vals) and not (math.isfinite(lo) and math.isfinite(hi)):
        raise OverflowError("the confidence interval of the mean is beyond the float range")
    return {
        "mean": _rnd(mu, ndigits),
        "lo": _rnd(lo, ndigits),
        "hi": _rnd(hi, ndigits),
        "n": n,
        "method": "student_t",
    }


# ---------------------------------------------------------------------------
# Effect sizes and multiple-comparison correction
# ---------------------------------------------------------------------------


def effect_label(d: Optional[float]) -> str:
    """Conventional Cohen's-d band for ``d`` (sign-insensitive)."""
    if d is None:
        return "unknown"
    abs_d = abs(d)
    if abs_d < 0.2:
        return "negligible"
    if abs_d < 0.5:
        return "small"
    if abs_d < 0.8:
        return "medium"
    return "large"


def adjust_pvalues(
    pvals: Sequence[Optional[float]], method: str = "holm", *, rounded: bool = True
) -> List[Optional[float]]:
    """Return multiplicity-adjusted p-values, preserving input order.

    ``holm`` (Holm-Bonferroni, step-down) controls the family-wise error rate
    and is the default: with one baseline and a handful of treatment arms the
    family is small and FWER is the honest target. ``bh``
    (Benjamini-Hochberg, step-up) controls the false discovery rate instead —
    use it when screening many arms and some false positives are tolerable.

    ``None`` entries (a test that could not run) stay ``None`` and are excluded
    from the family size, so an unavailable test never inflates the others.

    Pass **unrounded** p-values. Correcting a rounded p multiplies its
    quantization error by the family size: a true p of 0.016666 in a family of
    three has an exact Holm p of 0.049998 (significant), but
    ``3 * round(0.016666, 4) = 0.0501`` (not significant). The correction math
    runs at full precision and only the returned values are rounded;
    ``rounded=False`` returns them unrounded, for a decision against alpha —
    the rounded 0.049998 displays as 0.05. To decide significance, use
    :func:`correct_family`, which returns both.
    """
    if method not in CORRECTIONS:
        raise ValueError(f"method must be one of {CORRECTIONS}, got {method!r}")

    def finish(p: float) -> Optional[float]:
        return round_p(p) if rounded else p

    indexed = [(i, p) for i, p in enumerate(pvals) if p is not None]
    out: List[Optional[float]] = [None] * len(pvals)
    m = len(indexed)
    if m == 0:
        return out

    if method == "holm":
        # Step-down: ascending p, multiplier (m - rank), enforce monotonicity.
        indexed.sort(key=lambda t: t[1])
        running = 0.0
        for rank, (idx, p) in enumerate(indexed):
            adj = min(1.0, (m - rank) * p)
            running = max(running, adj)
            out[idx] = finish(running)
    else:
        # Step-up: descending p, multiplier m / rank, enforce monotonicity.
        indexed.sort(key=lambda t: t[1], reverse=True)
        running = 1.0
        for pos, (idx, p) in enumerate(indexed):
            rank = m - pos
            adj = min(1.0, p * m / rank)
            running = min(running, adj)
            out[idx] = finish(running)

    return out


def correct_family(
    pvals: Sequence[Optional[float]], method: str = "holm"
) -> List[Tuple[Optional[float], Optional[bool]]]:
    """Return ``(display p, significant)`` per input, in input order.

    The verdict is ``adjusted < ALPHA`` on the unrounded adjusted p, and the
    display p is that value rounded to 4 decimals. Deciding on the rounded
    value flips the verdict at the boundary (see :func:`adjust_pvalues`).
    Both entries are ``None`` where the input p is ``None``.
    """
    exact = adjust_pvalues(pvals, method=method, rounded=False)
    return [
        (None, None) if adj is None else (round_p(adj), adj < ALPHA)
        for adj in exact
    ]


def reachable_pvals(
    pvals: Sequence[Optional[float]], n_changed: Sequence[int]
) -> List[Optional[float]]:
    """``pvals`` with ``None`` where the floor rule bars the result: its p cannot go below :data:`ALPHA`.

    Such a result can never reject, so it stays out of the multiplier (Tarone's
    argument); the others are corrected as if it were not there
    (https://github.com/intel/dokimi/issues/478).
    """
    return [
        None if p is not None and min_sign_flip_p(k) >= ALPHA else p
        for p, k in zip(pvals, n_changed, strict=True)
    ]


# ---------------------------------------------------------------------------
# Paired comparison
# ---------------------------------------------------------------------------


def round_p(p: Optional[float]) -> Optional[float]:
    """Round a p-value without flattening very small ones to ``0.0``.

    Plain ``round(p, 4)`` turns 3e-8 into 0.0, which reads as an impossible
    exact zero in the saved artifact. Values at or above 1e-4 round to 4
    decimals; smaller ones keep 3 significant digits.
    """
    if p is None:
        return None
    p = float(p)
    if p >= 1e-4:
        return round(p, 4)
    return float(f"{p:.3g}")


def _pow2_scale(vals: Sequence[float]) -> float:
    """The power of two at or below ``max(abs(vals))``: dividing by it is exact and leaves each value under 2."""
    return math.ldexp(1.0, math.frexp(max(abs(v) for v in vals))[1] - 1)


def mean_in_range(values: Sequence[float]) -> float:
    """``sum(values) / len(values)``, averaging exactly (``statistics.mean``) when the sum of finite values leaves the float range."""
    mu = sum(values) / len(values)
    if math.isfinite(mu) or not all(math.isfinite(v) for v in values):
        return mu
    # The sum left the float range though every value is finite: average exactly (dividing by a scale would underflow a small term before the large ones cancel).
    return statistics.mean(values)


def _sample_sd(vals: Sequence[float]) -> float:
    if len(vals) < 2:
        return 0.0
    mu = mean_in_range(vals)
    devs = [x - mu for x in vals]
    if all(math.isfinite(v) for v in vals) and not all(math.isfinite(d) for d in devs):
        # A deviation left the float range (values near +-1e308 of both signs): work on scaled values.
        scale = _pow2_scale(vals)
        return scale * _sample_sd([v / scale for v in vals])
    # Scaled so that squaring a deviation of 1e200 cannot overflow: https://github.com/intel/dokimi/issues/475
    scale = _pow2_scale(devs)
    return scale * math.sqrt(sum((d / scale) ** 2 for d in devs) / (len(vals) - 1))


#: z for a two-sided 95% interval.
_Z95 = 1.959963984540054


def wilson(p: float, n: float, z: float = _Z95) -> Tuple[float, float]:
    """Wilson interval (95% by default) for a mean ``p`` observed over ``n`` trials; ``(0.0, 1.0)`` at n = 0.

    The one Wilson formula: judge validity, and the count callers through ``binary_stats.wilson_interval``.
    No trial bounds nothing, which is also the interval's limit as n -> 0.
    """
    if n == 0:
        return (0.0, 1.0)
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(max(0.0, p * (1.0 - p)) / n + z2 / (4 * n * n)) / denom
    # Clamped to contain p: at p = 1.0, centre + half is 0.9999999999999999 for
    # some n, so 10/10 cleared a 1.0 gate while 20/20 straddled it.
    return (max(0.0, min(p, centre - half)), min(1.0, max(p, centre + half)))


def paired_differences(treatment: Sequence[float], control: Sequence[float]) -> List[float]:
    """``treatment - control`` pair by pair; finite inputs whose difference leaves the float range raise.

    A NaN or inf in the input keeps its meaning in the delta: https://github.com/intel/dokimi/issues/599
    """
    return [checked_delta(t, c) for t, c in zip(treatment, control, strict=True)]


def paired_vectors(
    evaluations: Iterable[RecordLike], arm_a: str, arm_b: str
) -> Tuple[List[float], List[float]]:
    """Per-question score vectors for ``arm_a`` and ``arm_b``, complete cases only.

    A question contributes a pair only when *both* arms produced an aggregate,
    which is what makes the downstream test genuinely paired. Order follows
    ``evaluations``.
    """
    a_vals: List[float] = []
    b_vals: List[float] = []
    for ev in records(evaluations, source="evaluations", kind="evaluations"):
        a, b = ev.score(arm_a), ev.score(arm_b)
        if a is not None and b is not None:
            a_vals.append(float(a))
            b_vals.append(float(b))
    return a_vals, b_vals


def paired_delta(evaluations: Iterable[Any], baseline_arm: str, arm_name: str) -> Optional[float]:
    """The mean of ``arm - baseline`` over the questions that both arms scored; ``None`` if none.

    A question one arm errored on (or left unscored) is not in the delta at all: the
    difference of two unpaired means would compare different questions.
    """
    arm_vals, base_vals = paired_vectors(evaluations, arm_name, baseline_arm)
    diffs = paired_differences(arm_vals, base_vals)
    return round(mean_in_range(diffs), 1) if diffs else None


@dataclass(frozen=True)
class PairedSummary:
    """Both arms of one question set over its complete pairs, and the delta between them.

    Every number is over the questions scored in both arms. The ``unpaired`` ones
    (scored in one arm, or neither) are left out of all of them and counted here,
    so no report can print a context mean over questions its baseline mean lacks.
    The values are unrounded: round only when rendering.
    """

    total: int
    paired: int
    unpaired: int
    with_mean: float
    without_mean: float
    delta_mean: Optional[float]
    with_min: float
    with_max: float
    without_min: float
    without_max: float
    delta_min: Optional[float]
    delta_max: Optional[float]
    improvements: int
    degradations: int
    neutral: int
    delta_overflow: int = 0


def _pair_delta(treatment: float, control: float) -> Optional[float]:
    """``treatment - control``, or ``None`` where the difference of two finite scores leaves the float range."""
    try:
        return checked_delta(treatment, control)
    except OverflowError:
        return None


def paired_summary(evaluations: Iterable[RecordLike]) -> PairedSummary:
    """The arms and their delta over the complete pairs of ``evaluations``.

    The delta is the difference of the two paired means, which is also the mean of the
    per-question deltas (``context - baseline``). Averaging each arm over *every* scored
    question instead gives two means over different questions, whose difference is not
    the delta the page prints beside them. An empty input gives zeros throughout.

    A pair whose two finite scores differ by more than the float range has no delta: the
    delta mean, min and max are then ``None`` (``delta_overflow`` counts those pairs) and the
    arm means, ranges and counts are kept. Such a pair is counted as an improvement or a
    degradation by comparing its two scores, not their difference.
    """
    # https://github.com/intel/dokimi/issues/830
    # Ask questions are graded by their own rubric: the pairs are the answer rows.
    recs = [r for r in records(evaluations, source="evaluations", kind="evaluations") if r.expected_outcome != ASK]
    with_s, without_s = paired_vectors(recs, CONTEXT, BASELINE)
    rows = [(t, c, _pair_delta(t, c)) for t, c in zip(with_s, without_s, strict=True)]
    deltas = [d for _, _, d in rows if d is not None]
    overflow = len(rows) - len(deltas)
    paired = len(rows)
    return PairedSummary(
        total=len(recs),
        paired=paired,
        unpaired=len(recs) - paired,
        with_mean=mean_in_range(with_s) if paired else 0.0,
        without_mean=mean_in_range(without_s) if paired else 0.0,
        delta_mean=None if overflow else mean_in_range(deltas) if paired else 0.0,
        with_min=min(with_s, default=0.0),
        with_max=max(with_s, default=0.0),
        without_min=min(without_s, default=0.0),
        without_max=max(without_s, default=0.0),
        delta_min=None if overflow else min(deltas, default=0.0),
        delta_max=None if overflow else max(deltas, default=0.0),
        improvements=sum(1 for t, c, d in rows if (t > c if d is None else d > 0)),
        degradations=sum(1 for t, c, d in rows if (t < c if d is None else d < 0)),
        neutral=sum(1 for _, _, d in rows if d == 0),
        delta_overflow=overflow,
    )


def point_biserial(flags: Sequence[bool], totals: Sequence[float]) -> Dict[str, Any]:
    """Discrimination of one binary item against respondents' total scores.

    Classical item analysis: an item that the strong respondents pass and the weak ones
    fail correlates positively with the total; one that everybody passes, or that the
    weak respondents pass more often, is not measuring what the total measures. Equal to
    the Pearson correlation between ``flags`` (0/1) and ``totals``, computed in the
    point-biserial form so the degenerate cases are explicit rather than a division error.

    Args:
        flags: Per-respondent pass/fail on this item.
        totals: Each respondent's total score, same order and length.

    Returns:
        ``{"r": float | None, "n": int, "n_pass": int, "reason": str | None}``. ``r`` is
        ``None`` when it is undefined: fewer than three respondents, no variance in the
        totals, a total that is not finite, or an item every respondent passed or failed.
        ``reason`` names which.
    """
    if len(flags) != len(totals):
        raise ValueError(
            f"point_biserial needs one total per flag, got {len(flags)} flags and "
            f"{len(totals)} totals; truncating would return a number for a mismatch"
        )
    pairs = [(bool(f), float(t)) for f, t in zip(flags, totals, strict=True)]
    n = len(pairs)
    n_pass = sum(1 for flag, _ in pairs if flag)
    if n < 3:
        return {"r": None, "n": n, "n_pass": n_pass, "reason": "fewer than 3 respondents"}
    if n_pass in (0, n):
        return {"r": None, "n": n, "n_pass": n_pass,
                "reason": "no variance in the item: every respondent scored it the same"}
    if not all(math.isfinite(t) for _, t in pairs):
        return {"r": None, "n": n, "n_pass": n_pass, "reason": "a total is not finite"}
    top = max(abs(t) for _, t in pairs)
    # r does not depend on the scale. Large totals would overflow a sum (#553); small ones fall under the floor of 1.0
    # in _is_degenerate and read as no variance (#601). Dividing by a power of two is exact.
    scale = _pow2_scale([top]) if top > 0 else 1.0
    pairs = [(flag, t / scale) for flag, t in pairs]
    all_totals = [t for _, t in pairs]
    sd = _sample_sd(all_totals)
    if _is_degenerate(mean_in_range(all_totals), sd):
        return {"r": None, "n": n, "n_pass": n_pass,
                "reason": "no variance in the totals: nothing for the item to discriminate"}
    mean_pass = mean_in_range([t for flag, t in pairs if flag])
    mean_fail = mean_in_range([t for flag, t in pairs if not flag])
    proportion = n_pass / n
    # Population sd, which is the point-biserial convention; _sample_sd is n-1.
    sd_pop = sd * ((n - 1) / n) ** 0.5
    r = (mean_pass - mean_fail) / sd_pop * (proportion * (1 - proportion)) ** 0.5
    return {"r": round(r, 4), "n": n, "n_pass": n_pass, "reason": None}


def _cohens_d(d_mean: float, d_sd: float) -> Optional[float]:
    """Cohen's d_z of the deltas (sample SD), descriptive: no verdict reads it."""
    if not _is_degenerate_at_scale(d_mean, d_sd, max(abs(d_mean), d_sd)):
        return round(d_mean / d_sd, 3)
    # Every pair identical: the limit of 0/0 here is a genuine null, and "0.0 (negligible)" says more than
    # "unknown"; a constant non-zero shift has an unbounded d_z, which None renders as "unknown".
    return 0.0 if d_mean == 0 else None


def describe_deltas(
    deltas: Sequence[float], *, confidence: float, seed: int, magnitudes: Optional[Sequence[float]] = None, counts: Optional[Tuple[float, float, float, str]] = None
) -> Dict[str, Any]:
    """Effect size, the sign-flip p, and the interval that inverts it, for a delta vector.

    ``p`` is the two-sided sign-flip p over the deltas not within ``EPS`` of 0
    (:func:`dokimi.eval.sign_flip.sign_flip_p`, exact up to 16 of them, Monte
    Carlo from ``seed`` above), or not within ``EPS`` times the larger value of
    their pair when ``magnitudes`` (:func:`dokimi.eval.sign_flip.pair_magnitudes`)
    are given and below 1, left unrounded for the caller to correct and
    then :func:`finalize_result`. Correcting an already-rounded p multiplies its
    quantization error by the family size: a true p of 0.016666 in a family of
    three gives an exact Holm p of 0.049998 (significant), but
    3 x round(0.016666, 4) = 0.0501 (not significant).

    ``ci_lo``/``ci_hi`` are every shift the same test does not reject at :data:`ALPHA`, uncorrected (``ci_method``
    ``sign_flip_inversion``), placed on 0 by that same ``p``: they exclude 0 exactly when ``p < ALPHA``. With
    ``counts`` (:func:`~dokimi.eval.pass_rate_interval.score_counts` of 0/1 values, a pair changed) they are Tango's interval
    instead (``tango_score``, :func:`~dokimi.eval.sign_flip.sign_flip_row`), which does not invert ``p``, or on pass rates over reps (``tango_score_clustered``, ``share_counts``, #2313). An end is
    ``None`` where it is open, as both are at 5 or fewer pairs and when every pair ties. ``exact`` holds the unrounded
    ends; the displayed ones are rounded to 4 places (2 significant digits where that would be 0), never onto or across
    0, and ``delta_mean`` (:func:`round_mean`: 2 places, or 2 significant digits under 0.005) is held inside them.

    ``significant`` is ``None`` ("could not tell", not "no") when there is no
    p, every delta tied, or when the floor ``2 / 2**k`` over the
    ``n_changed`` = k changed pairs is not below :data:`ALPHA`: at 5 or fewer
    changed pairs no data whatsoever could give a positive verdict, however many
    tied pairs there are. Otherwise it is ``p < ALPHA``.

    ``confidence`` must be 0.95: the interval inverts the test at
    :data:`ALPHA`, so another level would no longer agree with the verdict.
    """
    if not math.isclose(confidence, 1.0 - ALPHA):
        raise ValueError(f"confidence must be {1.0 - ALPHA}: the interval inverts the test at alpha {ALPHA}")
    d = [float(x) for x in deltas]
    d_mean = mean_in_range(d)
    d_sd = _sample_sd(d)
    cohens_d = _cohens_d(d_mean, d_sd)
    if all(math.isfinite(x) for x in d):
        if not math.isfinite(d_sd):  # the spread of finite deltas past the float range: refused, as before
            raise OverflowError("the sd of the deltas leaves the float range")
        row = sign_flip_row(d, seed=seed, exact=True, magnitudes=magnitudes, counts=counts)
        p, lo, hi, shown_lo, shown_hi, method = row["p"], row["lo"], row["hi"], row["ci_lo"], row["ci_hi"], row["method"]
    else:  # a NaN delta is no evidence either way: no p, no verdict, open ends
        p, lo, hi, shown_lo, shown_hi, method = None, None, None, None, None, METHOD
    n_changed = sum(1 for x, w in zip(d, tie_widths(magnitudes, len(d)), strict=True) if abs(x) > w)

    return {
        "n": len(d),
        "delta_mean": within(round_mean(d_mean), shown_lo, shown_hi),
        "delta_std": round_off_zero(d_sd, 2),
        "cohens_d": cohens_d,
        "effect": effect_label(cohens_d),
        "ci_lo": shown_lo,
        "ci_hi": shown_hi,
        "ci_confidence": confidence,
        "ci_method": method,
        # The fields above are rounded for display; a consumer that re-derives a verdict
        # or publishes the effect reads these. p_adjusted is set with the family correction.
        "exact": {"delta_mean": d_mean, "ci_lo": lo, "ci_hi": hi},
        "p": p,
        "n_changed": n_changed,
        "significant": None if p is None or min_sign_flip_p(n_changed) >= ALPHA else p < ALPHA,
        # Filled in by apply_correction() once the family size is known.
        "p_adjusted": None,
        "significant_adjusted": None,
    }


def finalize_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """Round ``p`` and ``p_adjusted`` in ``result`` in place, once, at the end."""
    for key in ("p", "p_adjusted"):
        if key in result:
            result[key] = round_p(result[key])
    return result


def paired_test(
    treatment: Sequence[float],
    control: Sequence[float],
    *,
    confidence: float = 0.95,
    seed: int = 0,
    rounded: bool = True, shares: bool = False,
) -> Optional[Dict[str, Any]]:
    """Paired comparison of ``treatment`` against ``control``: :func:`describe_deltas` of their differences.

    Returns ``None`` when the vectors are empty, mismatched in length, or hold
    fewer than two pairs. From two pairs on the sign-flip test runs and ``p`` is
    reported; ``significant`` is ``None`` where it has no p or the floor rule
    leaves no verdict. No multiplicity correction: ``p_adjusted`` and
    ``significant_adjusted`` stay ``None``. ``rounded=False`` leaves ``p``
    unrounded for a caller that corrects it first, then :func:`finalize_result`. ``shares``: pass rates over reps, ``share_counts``.
    """
    if len(treatment) != len(control) or len(treatment) < 2:
        return None
    deltas = paired_differences(treatment, control)
    result = describe_deltas(deltas, confidence=confidence, seed=seed, magnitudes=pair_magnitudes(treatment, control), counts=(share_counts if shares else score_counts)(treatment, control))
    return finalize_result(result) if rounded else result


def arm_significance(
    evaluations: Iterable[RecordLike],
    baseline_arm: str,
    arms: Optional[Sequence[str]] = None,
    *,
    correction: str = "holm",
    confidence: float = 0.95,
    seed: int = 0,
) -> Dict[str, Dict[str, Any]]:
    """Test every non-baseline arm against one *shared* baseline.

    Pairing happens per question against the same baseline sample, so the arms
    are mutually comparable — the deltas differ only by treatment, not by a
    re-sampled control. Each arm with 2+ pairs gets :func:`describe_deltas`;
    its sign-flip ``p`` is then corrected across the arms tested in this call
    (:func:`apply_correction`, :func:`adjust_pvalues`). The interval stays
    uncorrected.
    """
    evaluations = records(evaluations, source="evaluations", kind="evaluations")
    if arms is None:
        seen: List[str] = []
        for ev in evaluations:
            for name in ev.conditions:
                if name not in seen:
                    seen.append(name)
        arms = seen

    targets = [a for a in arms if a != baseline_arm]
    out: Dict[str, Dict[str, Any]] = {}
    for arm in targets:
        treat, base = paired_vectors(evaluations, arm, baseline_arm)
        # describe_deltas, not paired_test: the correction below must see the
        # raw p-values, and paired_test rounds on the way out.
        if len(treat) == len(base) and len(treat) >= 2:
            out[arm] = describe_deltas(
                paired_differences(treat, base),
                confidence=confidence,
                seed=seed,
                magnitudes=pair_magnitudes(treat, base),
                counts=score_counts(treat, base),
            )

    ordered = [a for a in targets if a in out]
    apply_correction(
        [out[a] for a in ordered], correction=correction, label="arms"
    )
    for arm in ordered:
        finalize_result(out[arm])
    return out


def set_exact_p_adjusted(results: Sequence[Dict[str, Any]], *, method: str) -> None:
    """Set ``exact.p_adjusted`` to the family correction of ``p`` before rounding (``None`` for a floor-bound result)."""
    ps = reachable_pvals([r["p"] for r in results], [r["n_changed"] for r in results])
    exact = adjust_pvalues(ps, method=method, rounded=False)
    for res, p in zip(results, exact, strict=True):
        if "exact" in res:
            res["exact"]["p_adjusted"] = p


def apply_correction(
    results: Sequence[Dict[str, Any]], *, correction: str, label: str
) -> None:
    """Correct the sign-flip ``p`` across one family of results, in place.

    ``results`` must still hold unrounded p-values. ``label`` names the family
    so a reader can tell which hypotheses were corrected together — arms and
    interaction contrasts are separate families, and pooling them would inflate
    the multiplier on both. A result under the floor rule (its ``n_changed``
    cannot give p < :data:`ALPHA`) stays out of the multiplier: its
    ``p_adjusted`` and ``significant_adjusted`` are ``None``, it still counts
    in ``family_size``, and ``family_tested`` counts only the results that can
    reach :data:`ALPHA`. ``significant_adjusted`` is ``None`` wherever
    ``significant`` is, else the corrected verdict.
    """
    ps = reachable_pvals([r["p"] for r in results], [r["n_changed"] for r in results])
    decided = correct_family(ps, method=correction)
    set_exact_p_adjusted(results, method=correction)
    tested = sum(1 for p in ps if p is not None)
    for res, (adj, adj_significant) in zip(results, decided, strict=True):
        res["p_adjusted"] = adj
        res["correction"] = correction
        res["correction_family"] = label
        # Members of the family, and how many yielded a testable p-value (the
        # effective multiplier — see adjust_pvalues).
        res["family_size"] = len(results)
        res["family_tested"] = tested
        res["significant_adjusted"] = None if res["significant"] is None else adj_significant
