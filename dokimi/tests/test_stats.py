# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for the paired-statistics helpers used by the N-arm comparison."""

import itertools
import math
import pytest

from dokimi.eval import stats
from dokimi.eval.interactions import (
    detect_factorial_cells, interaction_significance, interaction_test,
)


# ---------------------------------------------------------------------------
# effect_label / adjust_pvalues
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "d,expected",
    [
        (None, "unknown"),
        (0.0, "negligible"),
        (0.19, "negligible"),
        (0.2, "small"),
        (-0.49, "small"),
        (0.5, "medium"),
        (-0.79, "medium"),
        (0.8, "large"),
        (-2.0, "large"),
    ],
)
def test_effect_label_bands(d, expected):
    assert stats.effect_label(d) == expected


def test_holm_is_step_down_and_monotone():
    # Smallest p gets the largest multiplier (m), the largest gets 1x.
    adj = stats.adjust_pvalues([0.01, 0.04, 0.03], method="holm")
    assert adj[0] == pytest.approx(0.03)  # 0.01 * 3
    assert adj[2] == pytest.approx(0.06)  # 0.03 * 2
    assert adj[1] == pytest.approx(0.06)  # 0.04 * 1, raised to stay monotone
    # Monotonicity in p-order must hold.
    assert adj[0] <= adj[2] <= adj[1]


def test_bh_is_less_conservative_than_holm():
    pvals = [0.01, 0.02, 0.03, 0.04]
    holm = stats.adjust_pvalues(pvals, method="holm")
    bh = stats.adjust_pvalues(pvals, method="bh")
    assert all(b <= h for b, h in zip(bh, holm, strict=True))


def test_adjust_pvalues_caps_at_one_and_preserves_order():
    adj = stats.adjust_pvalues([0.9, 0.8], method="holm")
    assert adj == [1.0, 1.0]


def test_adjust_pvalues_skips_none_without_inflating_family():
    # Family size is 1, so the single real p-value is unchanged.
    adj = stats.adjust_pvalues([None, 0.02, None], method="holm")
    assert adj[0] is None and adj[2] is None
    assert adj[1] == pytest.approx(0.02)


def test_adjust_pvalues_rejects_unknown_method():
    with pytest.raises(ValueError):
        stats.adjust_pvalues([0.1], method="sidak")


# ---------------------------------------------------------------------------
# pairing
# ---------------------------------------------------------------------------


_QIDS = itertools.count()


def _ev(**arms):
    """One arms.v1 evaluation as ``ArmRunner.judge`` writes it (an id, a score block per arm)."""
    return {"question_id": f"q{next(_QIDS)}",
            "scores": {k: {"aggregate": v} for k, v in arms.items() if v is not None}}


def test_paired_vectors_keeps_complete_cases_only():
    evaluations = [
        _ev(baseline=50, skill=60),
        _ev(baseline=40, skill=None),  # skill missing -> dropped
        _ev(baseline=None, skill=70),  # baseline missing -> dropped
        _ev(baseline=55, skill=65),
    ]
    treat, base = stats.paired_vectors(evaluations, "skill", "baseline")
    assert treat == [60.0, 65.0]
    assert base == [50.0, 55.0]


def test_paired_vectors_ignores_malformed_score_blocks():
    evaluations = [
        {"question_id": "m1", "scores": {"baseline": {"aggregate": "n/a"}, "skill": {"aggregate": 60}}},
        {"question_id": "m2", "scores": {"baseline": None, "skill": {"aggregate": 60}}},
        _ev(baseline=50, skill=60),
    ]
    treat, base = stats.paired_vectors(evaluations, "skill", "baseline")
    assert treat == [60.0] and base == [50.0]


# ---------------------------------------------------------------------------
# paired_test
# ---------------------------------------------------------------------------


def test_paired_test_reports_delta_effect_and_ci():
    control = [50, 52, 48, 51, 49, 50]
    treatment = [60, 62, 58, 61, 59, 60]  # uniform +10
    res = stats.paired_test(treatment, control)
    assert res["n"] == 6
    assert res["delta_mean"] == pytest.approx(10.0)
    assert res["delta_std"] == pytest.approx(0.0)
    # Zero variance with a non-zero shift: d_z is unbounded, so it is reported
    # as unknown rather than 0.0 — which would have read as "negligible" for a
    # perfectly consistent +10 shift.
    assert res["cohens_d"] is None
    assert res["effect"] == "unknown"
    assert res["ci_lo"] == pytest.approx(10.0)
    assert res["ci_hi"] == pytest.approx(10.0)


def test_identical_scores_are_a_genuine_zero_effect():
    res = stats.paired_test([50, 51, 52], [50, 51, 52])
    assert res["delta_mean"] == 0.0
    assert res["cohens_d"] == 0.0
    assert res["effect"] == "negligible"


def test_paired_test_gives_a_constant_shift_its_sign_flip_p_and_verdict():
    # The sign-flip test has no zero-variance failure: six +10 deltas are 2 / 2**6 under the null.
    res = stats.paired_test([60] * 6, [50] * 6)
    assert res["delta_std"] == pytest.approx(0.0)
    assert (res["p"], res["n_changed"], res["significant"]) == (0.0312, 6, True)
    assert (res["ci_lo"], res["ci_hi"], res["cohens_d"]) == (10.0, 10.0, None)


def test_paired_test_detects_a_real_effect():
    control = [50, 52, 48, 51, 49, 50, 53, 47]
    treatment = [62, 65, 59, 64, 60, 63, 66, 58]
    res = stats.paired_test(treatment, control)
    assert res["delta_mean"] > 10
    assert res["p"] == 0.0078  # every one of the 8 deltas positive: 2 / 2**8
    assert res["significant"] is True
    assert res["effect"] == "large"
    # CI on a clear effect must exclude zero.
    assert (res["ci_lo"], res["ci_hi"]) == (11.0, 13.0)


def test_paired_test_finds_no_effect_in_noise():
    control = [50, 55, 45, 60, 40, 52, 48, 58]
    treatment = [51, 54, 46, 59, 41, 51, 49, 57]
    res = stats.paired_test(treatment, control)
    assert res["significant"] is False


def test_paired_test_rejects_mismatched_or_tiny_input():
    assert stats.paired_test([1, 2], [1]) is None
    assert stats.paired_test([1], [1]) is None
    assert stats.paired_test([], []) is None


def test_paired_test_reports_p_under_the_floor_with_no_verdict_and_open_ends():
    # 4 changed pairs: p cannot go below 2 / 2**4, so the test runs and gives no verdict.
    res = stats.paired_test([60, 61, 62, 63], [50, 51, 52, 53])
    assert (res["n"], res["n_changed"], res["p"]) == (4, 4, 0.125)
    assert res["significant"] is None
    assert (res["ci_lo"], res["ci_hi"]) == (None, None)
    assert res["delta_mean"] == pytest.approx(10.0)


# ---------------------------------------------------------------------------
# arm_significance
# ---------------------------------------------------------------------------


def _factorial_evaluations():
    """Six questions x four arms; skill helps a lot, docs barely.

    Per-question jitter keeps the deltas from being constant, so d_z is
    defined. Mean deltas remain exactly +2 / +12 / +6; docs has one tied pair
    (5 changed, under the floor), the other two arms 6 changed pairs of one sign.
    """
    base = [50, 52, 48, 51, 49, 53]
    jitter = [1, -1, 2, -2, 1, -1]  # sums to zero
    docs = [b + 2 + j for b, j in zip(base, jitter, strict=True)]
    skill = [b + 12 - j for b, j in zip(base, jitter, strict=True)]
    combined = [b + 6 + j for b, j in zip(base, jitter, strict=True)]  # sub-additive
    return [
        _ev(baseline=b, docs=d, **{"skill:x": s, "docs+skill:x": c})
        for b, d, s, c in zip(base, docs, skill, combined, strict=True)
    ]


def test_arm_significance_shares_one_baseline_across_arms():
    evaluations = _factorial_evaluations()
    res = stats.arm_significance(
        evaluations, "baseline", ["baseline", "docs", "skill:x", "docs+skill:x"]
    )
    assert "baseline" not in res  # baseline is not tested against itself
    assert set(res) == {"docs", "skill:x", "docs+skill:x"}
    # Deltas are exact because every arm was paired to the same control.
    assert res["docs"]["delta_mean"] == pytest.approx(2.0)
    assert res["skill:x"]["delta_mean"] == pytest.approx(12.0)
    assert res["docs+skill:x"]["delta_mean"] == pytest.approx(6.0)
    # Every arm reports the same family size and correction method.
    for sig in res.values():
        assert sig["correction"] == "holm"
        assert sig["family_size"] == 3
        # docs has 5 changed pairs (no verdict under the floor): a member, but out of the multiplier.
        assert sig["family_tested"] == 2


def test_arm_significance_infers_arms_when_not_given():
    res = stats.arm_significance(_factorial_evaluations(), "baseline")
    assert set(res) == {"docs", "skill:x", "docs+skill:x"}


def test_arm_significance_adjusted_p_is_never_below_raw():
    res = stats.arm_significance(_factorial_evaluations(), "baseline")
    assert res["docs"]["p_adjusted"] is None  # under the floor: never corrected in the family
    for sig in (res["skill:x"], res["docs+skill:x"]):
        assert sig["p_adjusted"] >= sig["p"]
        # A corrected verdict can only be stricter than the uncorrected one.
        assert not (sig["significant_adjusted"] and not sig["significant"])


def test_arm_significance_bh_correction_selectable():
    res = stats.arm_significance(
        _factorial_evaluations(), "baseline", correction="bh"
    )
    assert all(sig["correction"] == "bh" for sig in res.values())


# ---------------------------------------------------------------------------
# factorial detection + interaction
# ---------------------------------------------------------------------------


def test_detect_factorial_cells_finds_combined_arm():
    arms = ["baseline", "docs", "skill:demo-skill", "docs+skill:demo-skill"]
    assert detect_factorial_cells(arms) == [
        ("docs", "skill:demo-skill", "docs+skill:demo-skill")
    ]


def test_detect_factorial_cells_requires_both_standalone_arms():
    # "docs" is present but the standalone skill arm is not -> not a 2x2 cell.
    assert detect_factorial_cells(["baseline", "docs", "docs+skill:x"]) == []


def test_detect_factorial_cells_ignores_three_way_combinations():
    arms = ["baseline", "a", "b", "c", "a+b+c"]
    assert detect_factorial_cells(arms) == []


def test_interaction_test_reports_negative_interference():
    res = interaction_test(
        _factorial_evaluations(),
        arm_a="docs",
        arm_b="skill:x",
        combined_arm="docs+skill:x",
        baseline_arm="baseline",
    )
    assert res["delta_a"] == pytest.approx(2.0)
    assert res["delta_b"] == pytest.approx(12.0)
    assert res["delta_combined"] == pytest.approx(6.0)
    assert res["additive_expectation"] == pytest.approx(14.0)
    # 6 - 14 = -8: combining the treatments loses 8 points against the sum.
    assert res["interaction"] == pytest.approx(-8.0)
    assert res["n"] == 6


def test_interaction_test_is_zero_for_perfectly_additive_arms():
    base = [50, 52, 48, 51, 49, 53]
    evaluations = [
        _ev(baseline=b, docs=b + 3, **{"skill:x": b + 7, "docs+skill:x": b + 10})
        for b in base
    ]
    res = interaction_test(
        evaluations,
        arm_a="docs",
        arm_b="skill:x",
        combined_arm="docs+skill:x",
        baseline_arm="baseline",
    )
    assert res["interaction"] == pytest.approx(0.0)
    assert res["additive_expectation"] == pytest.approx(res["delta_combined"])


def test_interaction_test_needs_all_four_cells_per_question():
    # Only two questions have all four arms scored.
    evaluations = [
        _ev(baseline=50, docs=52, **{"skill:x": 62, "docs+skill:x": 56}),
        _ev(baseline=52, docs=54, **{"skill:x": 64, "docs+skill:x": 58}),
        _ev(baseline=48, docs=50, **{"skill:x": 60}),  # combined missing
    ]
    res = interaction_test(
        evaluations,
        arm_a="docs",
        arm_b="skill:x",
        combined_arm="docs+skill:x",
        baseline_arm="baseline",
    )
    assert res["n"] == 2


def test_interaction_test_returns_none_without_enough_complete_cases():
    evaluations = [_ev(baseline=50, docs=52, **{"skill:x": 62, "docs+skill:x": 56})]
    assert (
        interaction_test(
            evaluations,
            arm_a="docs",
            arm_b="skill:x",
            combined_arm="docs+skill:x",
            baseline_arm="baseline",
        )
        is None
    )


# ---------------------------------------------------------------------------
# Regression guards for behaviour that mutation testing found unpinned
# ---------------------------------------------------------------------------


def test_cohens_d_uses_the_sample_sd_not_the_population_sd():
    """Pins d_z numerically, so a silent ddof=1 -> ddof=0 drift fails here.

    Every other assertion in this file checks the coarse `effect` band, which
    the sqrt((n-1)/n) factor does not move at these sample sizes.
    """
    # Deltas: +10, +20, +30, +10, +20, +30. mean = 20, ddof=1 SD = 8.94427.
    control = [50] * 6
    treatment = [60, 70, 80, 60, 70, 80]
    res = stats.paired_test(treatment, control)
    assert res["delta_std"] == pytest.approx(8.94, abs=0.005)
    # 20 / 8.94427 = 2.236. The population SD (8.1650) would give 2.449.
    assert res["cohens_d"] == pytest.approx(2.236, abs=0.001)


def test_bh_enforces_step_up_monotonicity():
    """A p-vector where the cumulative min actually bites.

    Raw BH for the 0.06 entry is 0.06 * 4/4 = 0.06 while the 0.04 entry at rank
    3 adjusts to 0.0533; without the running minimum the sorted output would not
    be monotone. The existing BH tests use a vector where every raw value lands
    on the same number, so the step is a no-op there.
    """
    raw = [0.01, 0.06, 0.03, 0.04]
    adjusted = stats.adjust_pvalues(raw, method="bh")
    by_raw = [adj for _, adj in sorted(zip(raw, adjusted, strict=True))]
    assert by_raw == sorted(by_raw)
    assert adjusted[1] == pytest.approx(0.06)
    assert adjusted[2] == pytest.approx(0.0533, abs=0.0001)
    assert adjusted[3] == pytest.approx(0.0533, abs=0.0001)


def test_bootstrap_ci_is_pinned_to_its_seed():
    """Locks the RNG stream, not merely that f(seed) equals itself.

    A same-seed-twice comparison cannot detect the seed being offset or the
    resampling loop changing shape, so committed CI numbers were never locked.
    """
    vals = [10, 12, 8, 11, 9, 30]
    ci = stats.bootstrap_ci(vals, seed=0, n_resamples=1000)
    assert ci["method"] == "percentile_bootstrap"
    assert ci["mean"] == pytest.approx(13.3333, abs=0.0001)
    pinned = (ci["lo"], ci["hi"])
    assert pinned == (9.1667, 20.0)
    # A different seed must move the interval; identical bounds would mean the
    # seed never reaches the resampler.
    other = stats.bootstrap_ci(vals, seed=7, n_resamples=1000)
    assert (other["lo"], other["hi"]) != pinned
    # And the same seed must still reproduce it exactly.
    assert (stats.bootstrap_ci(vals, seed=0, n_resamples=1000)["lo"],
            stats.bootstrap_ci(vals, seed=0, n_resamples=1000)["hi"]) == pinned


def test_bootstrap_percentile_indices_are_symmetric():
    """Equal numbers of resamples must fall outside each tail."""
    vals = list(range(1, 21))
    ci = stats.bootstrap_ci(vals, confidence=0.90, seed=3, n_resamples=1000)
    mean = sum(vals) / len(vals)
    assert ci["lo"] < mean < ci["hi"]
    assert abs((mean - ci["lo"]) - (ci["hi"] - mean)) < 0.5


def test_mean_ci_is_coherent_with_the_t_test():
    """mean_ci's interval excludes zero exactly when a one-sample t test rejects."""
    sp_stats = pytest.importorskip("scipy.stats")
    shifted = [3, 2, 2, 3, 2, 2, 3, 2]
    noise = [1, -1, 1, -1, 1, -1, 1, -1]
    for deltas, rejects in ((shifted, True), (noise, False)):
        ci = stats.mean_ci(deltas)
        assert ci["method"] == "student_t"
        assert bool(sp_stats.ttest_1samp(deltas, 0.0).pvalue < stats.ALPHA) is rejects
        assert bool(ci["lo"] > 0 or ci["hi"] < 0) is rejects


def test_paired_test_interval_is_coherent_with_its_sign_flip_p():
    """The paired interval inverts the sign-flip test: it excludes zero exactly when p < ALPHA."""
    res = stats.paired_test([53, 54, 50, 54, 51, 52, 56, 49], [50, 52, 48, 51, 49, 50, 53, 47])
    assert res["ci_method"] == "sign_flip_inversion"
    assert (res["p"], res["ci_lo"], res["ci_hi"]) == (0.0078, 2.0, 3.0)
    noise = stats.paired_test([51, 54, 46, 59, 41, 51, 49, 57], [50, 55, 45, 60, 40, 52, 48, 58])
    assert (noise["p"], noise["ci_lo"], noise["ci_hi"]) == (1.0, -1.0, 1.0)


def test_mean_ci_falls_back_and_collapses_on_degenerate_input():
    assert stats.mean_ci([])["method"] == "none"
    degenerate = stats.mean_ci([7.0] * 5)
    assert (degenerate["lo"], degenerate["hi"]) == (7.0, 7.0)
    assert degenerate["method"] == "degenerate"


@pytest.mark.parametrize("confidence", [0.0, 1.0, 1.5, -0.2])
def test_mean_ci_rejects_a_confidence_outside_zero_one(confidence):
    """The Student-t path must refuse what the bootstrap path refuses.

    Without the check, ``confidence=1.5`` reaches ``t.ppf`` outside (0, 1) and
    the interval comes back as ``nan`` bounds instead of an error.
    """
    with pytest.raises(ValueError, match="confidence"):
        stats.mean_ci([50.0, 52.0, 48.0, 51.0], confidence=confidence)


def test_near_zero_variance_is_treated_as_degenerate():
    """Float noise must not become an "effect: large" verdict.

    Judge aggregates are weighted means, so a constant shift computed in
    floating point lands at sd ~ 1e-15, which an exact ``sd == 0.0`` guard lets
    through as d_z ~ 1e13. The guard is for d_z only: the shift gets its sign-flip p.
    """
    control = [50.0] * 6
    treatment = [60.0, 60.0, 60.0, 60.0, 60.0, 60.0 + 1e-13]
    res = stats.paired_test(treatment, control)
    assert res["cohens_d"] is None
    assert res["effect"] == "unknown"
    assert (res["p"], res["significant"]) == (0.0312, True)


def test_tied_pairs_leave_the_sign_flip_p_and_set_its_floor():
    """At 0 a tied pair carries no sign: 20 pairs with 15 ties cannot go below 2 / 2**5."""
    control = [50] * 20
    treatment = [50] * 15 + [51, 52, 53, 54, 55]  # 15 ties, 5 positive deltas
    res = stats.paired_test(treatment, control)
    assert (res["n"], res["n_changed"], res["p"]) == (20, 5, 0.0625)
    # Under the floor no data could give a positive verdict: None ("could not tell"), not False.
    assert res["significant"] is None
    # Off 0 the ties count again, so the interval is bounded even with 5 changed pairs.
    assert (res["ci_lo"], res["ci_hi"]) == (0.0, 1.5)


def test_correction_runs_on_unrounded_pvalues():
    """Holm must multiply the raw p, not its 4-decimal rendering.

    ``3 * round(0.0166666, 4) = 0.0501`` (not significant) versus the exact
    0.05 boundary — rounding first can flip the verdict.
    """
    adjusted = stats.adjust_pvalues([0.0166666, 0.5, 0.9], method="holm")
    assert adjusted[0] == pytest.approx(0.05, abs=1e-4)
    assert adjusted[0] < 0.0501


def test_detect_factorial_cells_handles_a_plus_inside_an_arm_name():
    """``skill:c++-guide`` must not defeat cell detection.

    Splitting on every "+" yields four parts here, so a ``len(parts) == 2``
    guard silently reports no interaction for an ordinary arm name.
    """
    arms = ["baseline", "docs", "skill:c++-guide", "docs+skill:c++-guide"]
    assert detect_factorial_cells(arms) == [
        ("docs", "skill:c++-guide", "docs+skill:c++-guide")
    ]


def test_interaction_significance_corrects_within_its_own_family():
    evaluations = _factorial_evaluations()
    arms = ["baseline", "docs", "skill:x", "docs+skill:x"]
    results = interaction_significance(evaluations, arms, "baseline")
    assert len(results) == 1
    res = results[0]
    assert res["correction_family"] == "interactions"
    assert res["family_size"] == 1
    # Single-member family: the adjusted p equals the raw one. The contrasts are -8 + jitter, all negative.
    assert res["p_adjusted"] == res["p"] == 0.0312
    assert (res["significant_adjusted"], res["ci_lo"], res["ci_hi"]) == (True, -10.0, -6.0)


def test_interaction_family_is_not_pooled_with_the_arm_family():
    """Two independent families, so neither inflates the other's multiplier."""
    evaluations = _factorial_evaluations()
    arms = ["baseline", "docs", "skill:x", "docs+skill:x"]
    per_arm = stats.arm_significance(evaluations, "baseline", arms)
    interactions = interaction_significance(evaluations, arms, "baseline")
    assert per_arm["docs"]["family_size"] == 3
    assert per_arm["docs"]["correction_family"] == "arms"
    assert interactions[0]["family_size"] == 1


def test_interaction_test_alone_reports_no_adjusted_keys():
    """One cell in isolation carries no multiplicity to correct for."""
    res = interaction_test(
        _factorial_evaluations(),
        arm_a="docs",
        arm_b="skill:x",
        combined_arm="docs+skill:x",
        baseline_arm="baseline",
    )
    assert "p_adjusted" not in res
    assert "significant_adjusted" not in res


def test_arm_significance_leaves_the_adjusted_verdict_unknown_when_no_test_ran():
    """None, not False: an untestable arm is not a demonstrated null."""
    evaluations = [
        _ev(baseline=50, docs=50, **{"skill:x": 51 + i}) for i in range(6)
    ]
    res = stats.arm_significance(
        evaluations, "baseline", ["baseline", "docs", "skill:x"]
    )
    # Every `docs` pair is tied: no sign to flip, so there is no p.
    assert res["docs"]["p"] is None
    assert res["docs"]["p_adjusted"] is None
    assert res["docs"]["significant_adjusted"] is None
    # The untestable arm must not inflate the tested arm's multiplier.
    assert res["skill:x"]["family_size"] == 2
    assert res["skill:x"]["family_tested"] == 1


# ---------------------------------------------------------------------------
# Pinned values at the boundaries (mutation pilot: each test below kills a
# surviving mutant of a comparison, an off-by-one or a dropped term)
# ---------------------------------------------------------------------------


def test_one_opposite_delta_keeps_the_sign_flip_p_above_alpha():
    """Flipping the -1 gives a larger |sum|, so 4 of 64 patterns reach it: p 0.0625 (a t test gave 0.0068)."""
    res = stats.paired_test([10, 11, 12, 10, 11, -1], [0] * 6)
    assert (res["p"], res["n_changed"]) == (0.0625, 6)
    assert res["significant"] is False  # 6 changed pairs: the floor 2 / 2**6 is below 0.05, so this is a "no"
    assert (res["ci_lo"], res["ci_hi"]) == (-1.0, 12.0)


def test_six_changed_pairs_are_the_fewest_that_can_be_significant():
    """The floor 2 / 2**k: 0.0625 at five changed pairs, 0.03125 at six."""
    five = stats.paired_test([1.0, 2.0, 3.0, 4.0, 5.0], [0.0] * 5)
    assert (five["n"], five["p"], five["significant"]) == (5, 0.0625, None)
    six = stats.paired_test([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], [0.0] * 6)
    assert (six["p"], six["significant"], six["ci_lo"], six["ci_hi"]) == (0.0312, True, 1.0, 6.0)


def test_under_the_floor_the_test_still_runs_and_reports_p():
    res = stats.paired_test([float(i) for i in range(5)], [0.5 * i for i in range(5)])
    assert (res["n"], res["n_changed"], res["p"]) == (5, 4, 0.125)  # the first pair is tied
    assert res["significant"] is None


def test_two_pairs_are_enough_for_a_description():
    res = stats.paired_test([1.0, 3.0], [0.0, 0.0])
    assert res["n"] == 2
    assert res["delta_mean"] == 2.0
    assert res["cohens_d"] == 1.414


def test_bootstrap_interval_uses_the_two_sided_alpha():
    # 10,000 resamples of [0, 1]: the 30th and 70th percentiles of the
    # resampled means are both 0.5 at confidence 0.4.
    res = stats.bootstrap_ci([0, 1], confidence=0.4)
    assert (res["lo"], res["hi"]) == (0.5, 0.5)


def test_bootstrap_interval_pins_the_tail_indices_and_the_seed():
    # Spread-out resampled means: a one-index shift in either tail, a one-sided alpha, or another seed moves the bounds.
    # 100 resamples at 0.8: alpha * 99 = 9.9, so the low index rounds to 10, not 9.
    ci = stats.bootstrap_ci([0, 1, 2, 3, 10, 4.5, 7.5], confidence=0.8, n_resamples=100, seed=7)
    assert (ci["lo"], ci["hi"]) == (2.0714, 5.7857)
    wide = stats.bootstrap_ci([0, 1, 2, 3, 10], confidence=0.8, n_resamples=200, seed=7)
    assert (wide["lo"], wide["hi"]) == (1.2, 5.0)


@pytest.mark.parametrize(
    ("confidence", "n_resamples", "expected"),
    [(0.95, 100, (1.2143, 6.5714)), (0.5, 50, (3.0, 4.9286))],
)
def test_bootstrap_interval_tails_are_symmetric_order_statistics(confidence, n_resamples, expected):
    # Literals from the original code. Dropping round() from either index, or using n_resamples
    # instead of n_resamples - 1, moves a bound by one order statistic on these (and not on the case above).
    ci = stats.bootstrap_ci([0, 1, 2, 3, 10, 4.5, 7.5], confidence=confidence, n_resamples=n_resamples, seed=7)
    assert (ci["lo"], ci["hi"]) == expected


def test_paired_test_rejects_a_length_mismatch_in_both_directions():
    assert stats.paired_test([1, 2, 3], [1, 2, 3, 4]) is None  # control longer
    assert stats.paired_test([1, 2, 3, 4], [1, 2, 3]) is None  # treatment longer


def test_mean_ci_forwards_the_confidence_and_the_seed_to_the_bootstrap_fallback(monkeypatch):
    seen = {}

    def fake(vals, confidence=None, **kw):
        seen.update(kw, confidence=confidence)
        return {"mean": 0.0, "lo": 0.0, "hi": 0.0, "n": len(vals)}

    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    monkeypatch.setattr(stats, "bootstrap_ci", fake)
    stats.mean_ci([1.0, 2.0, 3.0], confidence=0.8, seed=7)
    assert seen == {"seed": 7, "confidence": 0.8, "ndigits": 4, "n_resamples": 10_000}


def test_mean_ci_falls_back_to_bootstrap_when_scipy_is_found_but_does_not_import(monkeypatch):
    # find_spec sees scipy even when a native dependency makes the import raise.
    def broken():
        raise ImportError("libgomp.so.1: cannot open shared object file")

    monkeypatch.setattr(stats, "HAS_SCIPY", True)
    monkeypatch.setattr(stats, "_sp_stats", broken)
    ci = stats.mean_ci([1.0, 2.0, 3.0])
    assert ci["method"] == "percentile_bootstrap"
    assert ci["n"] == 3


def test_bootstrap_ci_defaults_are_pinned():
    """bootstrap_ci's default seed and n_resamples set the interval of its callers that pass none
    (mean_ci's SciPy-absent fallback among them)."""
    ci = stats.bootstrap_ci([0.12, 0.47, 0.83, 0.31, 0.95, 0.58, 0.06, 0.74, 0.29, 0.66, 0.41, 0.88])
    assert (ci["lo"], ci["hi"]) == (0.3617, 0.6842)


def test_bootstrap_with_one_resample_collapses_to_it():
    # Seed 0 draws index 1 twice: the one resample's mean is 1.0, and both
    # clamped indices read it. A seed or resampling change moves that literal.
    res = stats.bootstrap_ci([0, 1], n_resamples=1)
    assert (res["lo"], res["hi"]) == (1.0, 1.0)
    assert res["n"] == 2


@pytest.mark.parametrize("confidence", [0.0, 1.0, 1.5])
def test_bootstrap_rejects_a_confidence_outside_the_open_interval(confidence):
    with pytest.raises(ValueError, match="confidence"):
        stats.bootstrap_ci([0, 1], confidence=confidence)


def test_empty_and_single_samples_have_exact_shapes():
    assert stats.bootstrap_ci([]) == {"mean": None, "lo": None, "hi": None, "n": 0}
    assert stats.bootstrap_ci([2.5]) == {"mean": 2.5, "lo": 2.5, "hi": 2.5, "n": 1}
    assert stats.mean_ci([]) == {
        "mean": None, "lo": None, "hi": None, "n": 0, "method": "none"
    }
    assert stats.mean_ci([5.0]) == {"mean": 5.0, "lo": 5.0, "hi": 5.0, "n": 1}


def test_mean_ci_bounds_clip_the_interval_and_nothing_else():
    vals = [0.2, 0.5, 0.9]
    free = stats.mean_ci(vals)
    clipped = stats.mean_ci(vals, bounds=(0.0, 1.0))
    assert (free["lo"], free["hi"]) == (-0.3391, 1.4057)
    assert (clipped["lo"], clipped["hi"]) == (0.0, 1.0)
    assert (clipped["mean"], clipped["n"], clipped["method"]) == (free["mean"], 3, "student_t")
    assert stats.mean_ci([0.4, 0.5, 0.6], bounds=(0.0, 1.0)) == stats.mean_ci([0.4, 0.5, 0.6])
    assert stats.mean_ci([], bounds=(0.0, 1.0))["lo"] is None


def test_mean_ci_bounds_are_rounded_like_the_interval_ends():
    vals = [0.2, 0.5, 0.9]
    assert (stats.mean_ci(vals, bounds=(0.123456, 0.987654))["lo"],
            stats.mean_ci(vals, bounds=(0.123456, 0.987654))["hi"]) == (0.1235, 0.9877)
    assert stats.mean_ci(vals, bounds=(0.123456, 0.987654), ndigits=None)["lo"] == 0.123456


def test_mean_ci_refuses_reversed_bounds_and_bounds_the_values_lie_outside():
    with pytest.raises(ValueError, match="lo <= hi"):
        stats.mean_ci([0.2, 0.5, 0.9], bounds=(1.0, 0.0))
    with pytest.raises(ValueError, match="overlap"):
        stats.mean_ci([5.0, 5.5, 6.0], bounds=(0.0, 1.0))
    with pytest.raises(TypeError):
        stats.mean_ci([0.2, 0.5], 0.95, 0, 4, (0.0, 1.0))  # type: ignore[misc]


def test_mean_ci_fallback_bootstrap_takes_n_resamples_and_the_bounds(monkeypatch):
    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    vals = [0.2, 0.5, 0.9]
    ci = stats.mean_ci(vals, bounds=(0.4, 0.6), n_resamples=50)
    assert ci["method"] == "percentile_bootstrap"
    assert (ci["lo"], ci["hi"]) == (0.4, 0.6)
    assert stats.mean_ci(vals, n_resamples=50) == stats.bootstrap_ci(vals, n_resamples=50)


def test_zero_variance_tolerance_is_relative_not_absolute():
    """The same noise is degenerate at a mean of 1e6 (tolerance 1e-3) and not at a mean of 1."""
    pytest.importorskip("scipy")
    big = [1e6 + (1e-4 if i % 2 else -1e-4) for i in range(8)]
    small = [1.0 + (1e-4 if i % 2 else -1e-4) for i in range(8)]
    assert stats.mean_ci(big)["method"] == "degenerate"
    assert stats.mean_ci(big)["n"] == 8
    assert stats.mean_ci(small)["method"] == "student_t"


def test_adjusted_pvalues_are_rounded_to_four_places_by_default():
    assert stats.adjust_pvalues([0.0123456]) == [0.0123]


def test_paired_test_rounds_the_sign_flip_p():
    treatment, control = [3, 5, 4, 6, 2, 7, 5], [1, 2, 2, 1, 2, 3, 1]
    assert stats.paired_test(treatment, control)["p"] == 0.0312
    assert stats.paired_test(treatment, control, rounded=False)["p"] == 2 / 2 ** 6


@pytest.mark.parametrize(
    "flags,totals,n_pass,reason",
    [
        ([True, False], [1, 2], 1, "fewer than 3 respondents"),
        ([True] * 3, [1, 2, 3], 3,
         "no variance in the item: every respondent scored it the same"),
        ([True, False, True], [2, 2, 2], 2,
         "no variance in the totals: nothing for the item to discriminate"),
    ],
)
def test_point_biserial_says_why_it_is_undefined(flags, totals, n_pass, reason):
    res = stats.point_biserial(flags, totals)
    assert res["r"] is None
    assert res["n"] == len(flags)
    assert res["n_pass"] == n_pass
    assert res["reason"] == reason


def test_arm_significance_refuses_a_confidence_its_interval_cannot_have():
    # The interval inverts the test at ALPHA; at another level it would disagree with the verdict.
    assert all(sig["ci_confidence"] == 0.95 for sig in stats.arm_significance(_factorial_evaluations(), "baseline").values())
    with pytest.raises(ValueError, match="confidence"):
        stats.arm_significance(_factorial_evaluations(), "baseline", confidence=0.8)


def test_arm_significance_includes_an_arm_with_two_pairs():
    res = stats.arm_significance(_factorial_evaluations()[:2], "baseline")
    assert set(res) == {"docs", "skill:x", "docs+skill:x"}
    assert all(sig["n"] == 2 for sig in res.values())


def test_arm_significance_leaves_out_an_arm_with_fewer_than_two_pairs():
    assert stats.arm_significance(_factorial_evaluations()[:1], "baseline") == {}
    assert stats.arm_significance([], "baseline") == {}


def test_arm_significance_correction_changes_the_adjusted_p():
    holm = stats.arm_significance(_factorial_evaluations(), "baseline")
    bh = stats.arm_significance(_factorial_evaluations(), "baseline", correction="bh")
    # p is 0.03125 twice and 0.0625 (docs, out of the multiplier): Holm takes 2 x 0.03125, BH 0.03125.
    assert holm["docs+skill:x"]["p_adjusted"] == 0.0625
    assert bh["docs+skill:x"]["p_adjusted"] == 0.0312
    assert holm["skill:x"]["significant_adjusted"] is False and bh["skill:x"]["significant_adjusted"] is True
    assert holm["docs"]["significant_adjusted"] is None and holm["docs"]["p_adjusted"] is None


def test_sample_sd_of_values_at_1e300_is_finite_and_scales_linearly():
    """Squaring a deviation of 1e300 overflowed: https://github.com/intel/dokimi/issues/475."""
    # [1, -1, 1, -1, 1, 1]: mean 1/3, squared deviations sum to 16/3, sd = sqrt(16/15).
    assert stats._sample_sd([1e300, -1e300, 1e300, -1e300, 1e300, 1e300]) == pytest.approx(
        4 / 15 ** 0.5 * 1e300, rel=1e-12
    )


def test_mean_and_sd_of_values_near_the_float_maximum_stay_finite():
    """The sum and the deviations left the float range though every value is finite: https://github.com/intel/dokimi/issues/553."""
    big = 1.7e308
    assert stats.mean_in_range([big, big, big, -big]) == pytest.approx(big / 2, rel=1e-12)
    # [1, -1, -1, -1, -1]: mean -3/5, so the first deviation is 1.6 * 1.7e308 in plain floats, yet the sd is sqrt(4/5) * 1.7e308.
    sd = stats._sample_sd([big, -big, -big, -big, -big])
    assert math.isfinite(sd)
    assert sd == pytest.approx((4 / 5) ** 0.5 * big, rel=1e-12)
    # [1, -1, -1] at 1.5e308: the first deviation is 2e308, the sd sqrt(4/3) * 1.5e308 = 1.732e308.
    sd = stats._sample_sd([1.5e308, -1.5e308, -1.5e308])
    assert math.isfinite(sd)
    assert sd == pytest.approx((4 / 3) ** 0.5 * 1.5e308, rel=1e-12)


def test_mean_of_ordinary_values_uses_sum_over_length():
    values = [0.1, 0.2, 0.3]
    assert stats.mean_in_range(values) == sum(values) / len(values)


def test_mean_of_huge_values_keeps_a_small_term_that_survives_the_cancellation():
    """Scaling the 1e-100 by 2**1023 would underflow it to zero before the large terms cancel."""
    big = 1.7e308
    assert stats.mean_in_range([big, big, -big, -big, 1e-100]) == pytest.approx(2e-101, rel=1e-12, abs=0.0)


def test_paired_test_keeps_two_significant_digits_of_a_tiny_delta_std():
    res = stats.paired_test([2e-12, 4e-12, 3e-12, 5e-12, 6e-12, 9e-12, 7e-12, 8e-12], [1e-12] * 8)  # #1225
    assert res["delta_std"] == 2.4e-12 and res["delta_mean"] == 4.5e-12
    assert stats.paired_test([1.0, 1.4, 0.8], [0.0] * 3)["delta_std"] == 0.31  # at 2 places as before


def test_paired_test_at_1e200_matches_the_scaled_down_deltas():
    """The sd overflowed here: https://github.com/intel/dokimi/issues/475."""
    small = [1.0, -1.0, 3.0, 2.0, 1.0, -1.0]
    ref = stats.paired_test(small, [0.0] * 6, rounded=False)
    res = stats.paired_test([d * 1e200 for d in small], [0.0] * 6, rounded=False)
    # Deltas with mean 5/6 and squared deviations summing to 77/6: sd = sqrt(77/30).
    assert res["delta_std"] == pytest.approx((77 / 30) ** 0.5 * 1e200, rel=1e-12)
    assert res["delta_mean"] == pytest.approx(5 / 6 * 1e200, rel=1e-12)
    assert res["cohens_d"] == ref["cohens_d"] == 0.52
    # The interval ends are searched for, not computed: they agree with the scaled-down ones to a tolerance, not to the bit.
    assert res["exact"]["ci_lo"] == pytest.approx(ref["exact"]["ci_lo"] * 1e200, rel=1e-6)
    assert res["exact"]["ci_hi"] == pytest.approx(ref["exact"]["ci_hi"] * 1e200, rel=1e-6)
    assert res["p"] == ref["p"]
    assert res["significant"] is ref["significant"]


def test_mean_ci_raises_when_the_interval_leaves_the_float_range():
    """A finite sd of 1.27e308 puts the t interval past the largest float: an error, not [-inf, inf]."""
    pytest.importorskip("scipy")
    with pytest.raises(OverflowError):
        stats.mean_ci([9e307, -9e307])
    with pytest.raises(OverflowError):  # the sd itself is inf
        stats.mean_ci([1.7e308, -1.7e308, 1.7e308])
    ci = stats.mean_ci([1e300, -1e300, 1e300], ndigits=None)
    assert ci["lo"] < 0 < ci["hi"] and ci["hi"] < float("inf")


def test_paired_test_raises_when_the_deltas_leave_the_float_range():
    """A spread past the float range would be an inf delta_std next to a finite mean: an error instead.

    Test-narrowed: 9e307 no longer raises. Its sd is 9.9e307, so the mean, sd and sign-flip sums are all computed (#832).
    """
    pytest.importorskip("scipy")
    with pytest.raises(OverflowError, match="the sd of the deltas leaves the float range"):
        stats.paired_test([1.7e308, -1.7e308] * 3, [0.0] * 6, rounded=False)
    res = stats.paired_test([1e300, -1e300] * 3, [0.0] * 6, rounded=False)
    assert res is not None and math.isfinite(res["delta_std"])


def test_importing_the_cli_does_not_load_scipy():
    # Loading scipy starts one OpenBLAS thread per core: on a 224-core box every
    # dokimi call, --help included, spent ~18 CPU-seconds on it.
    import subprocess
    import sys
    from pathlib import Path

    code = "import sys, dokimi.cli; print(sorted(m for m in ('scipy', 'numpy') if m in sys.modules))"
    project = Path(__file__).resolve().parents[1]
    assert subprocess.check_output([sys.executable, "-c", code], text=True, cwd=project).strip() == "[]"
