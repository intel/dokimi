# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The interval of a ``repo compare`` gate row of pass rates over runs (#2118).

Such a row takes Tango's score interval on the run pairs its rates imply, scaled by the tasks' design effect
(``delta.method`` ``tango_score_clustered``, dokimi/eval/pass_rate_interval.py), where the sign-flip inversion
covered 90.1% at 12 tasks near a pass rate of 0.9 over 3 runs. A row whose runs are not known keeps the inversion;
``arms run --reps`` passes its reps (tests/test_arms_reps.py).
"""

from __future__ import annotations

import math
import random

import pytest

from dokimi.eval import stats
from dokimi.eval.paired_proportion import paired_delta_ends
from dokimi.eval.pass_rate_interval import fewest_runs, score_counts, share_counts
from dokimi.repos.compare import _reading_notes, sign_flip_summary
from dokimi.repos.ledger import _interval_note


def _gate(treatment: list[float], baseline: list[float], runs: int | None = 3, measure: str = "gate") -> dict:
    pairs = [{"task": f"t{i}", "baseline": b, "treatment": t, "delta": t - b}
             for i, (t, b) in enumerate(zip(treatment, baseline, strict=True))]
    if runs is not None:
        pairs = [{**p, "n_baseline": runs, "n_treatment": runs} for p in pairs]
    return {**sign_flip_summary(pairs, measure), "measure": measure}


def test_the_counts_are_the_run_pairs_a_tasks_rates_imply():
    # docs/repo-evaluation-contract.md: gained r * sum(t (1 - b)), lost r * sum(b (1 - t)) over n * r run pairs (#2118)
    gained, lost, n, method = score_counts([2 / 3, 1 / 3], [1 / 3, 1 / 3], 3)
    assert (gained, lost, n, method) == (pytest.approx(2.0), pytest.approx(1.0), 6, "tango_score_clustered")


def test_tasks_that_spread_more_than_their_runs_divide_the_counts_by_the_design_effect():
    # two tasks up by 1, one level at 1/3: the task deltas spread past the run pairs', so the counts shrink by
    # one factor and the delta they give is the mean delta (#2118)
    gained, lost, n, method = score_counts([1.0, 0.0, 1.0, 1 / 3], [0.0, 0.0, 0.0, 1 / 3], 3)
    assert (gained, lost, n, method) == (pytest.approx(65 / 27), pytest.approx(6.5 / 27), pytest.approx(13 / 3),
                                         "tango_score_clustered")
    assert (gained - lost) / n == pytest.approx(0.5)  # the mean of the task deltas 1, 0, 1, 0
    assert n < 4 * 3


@pytest.mark.parametrize(("treatment", "baseline", "runs"), [
    ([2 / 3, 1 / 3], [1 / 3, 1 / 3], None),   # runs not known: an arms row of judge aggregates
    ([2 / 3, 1 / 3], [1 / 3, 1 / 3], 1),      # one run a task is pass/fail or nothing
    ([2 / 3] * 8, [2 / 3] * 8, 3),            # every task tied: the inversion's open ends
    ([2 / 3], [1 / 3], 3),                    # one task
])
def test_a_row_without_known_runs_a_change_or_two_tasks_keeps_the_inversion(treatment, baseline, runs):
    assert score_counts(treatment, baseline, runs) is None


def test_a_pass_fail_row_keeps_tangos_counts_whatever_the_runs():
    assert score_counts([1.0, 1.0, 0.0], [0.0, 1.0, 1.0], 3) == (1, 1, 3, "tango_score")


def test_only_a_gate_row_whose_pairs_count_their_runs_takes_the_clustered_interval():
    t, b = [2 / 3] * 6 + [1 / 3] * 2, [1 / 3] * 8
    assert _gate(t, b)["delta"]["method"] == "tango_score_clustered"
    assert _gate(t, b, runs=None)["delta"]["method"] == "sign_flip_inversion"  # pairs that count no runs
    assert _gate(t, b, measure="score")["delta"]["method"] == "sign_flip_inversion"  # a score in thirds is no rate
    assert stats.paired_test(t, b)["ci_method"] == "sign_flip_inversion"  # an arms row: its runs are not known


def test_the_fewest_runs_behind_a_value_read_the_row():
    # 3 runs at baseline and 4 with the treatment: the row is read at 3, the narrower count
    t, b = [2 / 3] * 6 + [1 / 3] * 2, [1 / 3] * 8
    pairs = [{"task": f"t{i}", "baseline": y, "treatment": x, "delta": x - y, "n_baseline": 3, "n_treatment": 4}
             for i, (x, y) in enumerate(zip(t, b, strict=True))]
    lo, hi = paired_delta_ends(*score_counts(t, b, 3)[:3])
    d = sign_flip_summary(pairs, "gate")["delta"]
    assert (d["lo"], d["hi"]) == (round(lo, 4), round(hi, 4)) == (-0.065, 0.5189)
    assert paired_delta_ends(*score_counts(t, b, 4)[:3])[0] > lo  # read at 4 runs it would be narrower


def test_one_task_of_fewer_runs_sets_the_runs_of_every_task():
    # the documented reading: 12 tasks at 0.4 to 0.8 over 5 runs, the last at 0.5 to 1.0 over 5 or over 2 (#2118)
    def interval(last_runs: int) -> tuple[float, float]:
        pairs = [{"task": f"t{i}", "baseline": b, "treatment": t, "delta": t - b,
                  "n_baseline": r, "n_treatment": r}
                 for i, (t, b, r) in enumerate([(0.8, 0.4, 5)] * 11 + [(1.0, 0.5, last_runs)])]
        d = sign_flip_summary(pairs, "gate")["delta"]
        return d["lo"], d["hi"]

    assert interval(5) == (0.2286, 0.5623)
    assert interval(2) == (0.0999, 0.6452)


def test_a_row_whose_pairs_do_not_all_count_both_sides_runs_is_read_at_no_runs():
    # a pair that counts its baseline cells and not its treatment's gives the row no runs to read it at (#2118)
    assert fewest_runs([{"n_baseline": 3, "n_treatment": 3}, {"n_baseline": 3}]) is None
    assert fewest_runs([{"n_baseline": 3, "n_treatment": 5}, {"n_baseline": 4, "n_treatment": 4}]) == 3


def test_a_row_whose_sides_differ_in_length_is_refused():
    # a row pairs its tasks one to one: a side with a task the other lacks is an error, not a shorter row (#2118)
    with pytest.raises(ValueError, match="shorter"):
        score_counts([0.6, 0.6, 0.6], [0.4, 0.4], 3)
    with pytest.raises(ValueError, match="shorter"):
        share_counts([0.6, 0.6, 0.6], [0.4, 0.4])


def test_a_score_interval_without_a_p_gets_no_note():
    # no p to disagree with: the ledger says nothing of the interval (#2118)
    entry = {"delta": {"method": "tango_score_clustered", "lo": -0.01, "hi": 0.39}, "p": None, "p_holm": None}
    assert _interval_note(entry, 0.05) is None


def test_an_interval_that_includes_0_against_a_p_below_005_is_flagged_and_noted():
    # ten tasks each one run of five up: p 0.002, but one run a task is within the run pairs' noise (#2118)
    row = _gate([0.6] * 10, [0.4] * 10, runs=5)
    assert (row["delta"]["lo"], row["delta"]["hi"], row["p"], row["interval_p_disagree"]) == (-0.0102, 0.3931, 0.001953,
                                                                                            True)
    assert _reading_notes([{**row, "p_holm": None}], 1) == [
        "  gate: the interval [-0.010, +0.393] includes 0 but p 0.001953 is < 0.05: the interval is Tango's score "
        "interval, not the sign-flip test's; p decides this row"]
    assert _interval_note({**row, "p_holm": None}, 0.05) == (
        "  the interval [-0.010, +0.393] includes 0 but p 0.001953 is < 0.05: the interval is Tango's score "
        "interval, not the sign-flip test's; p decides this result")


def test_an_interval_that_agrees_with_its_p_gets_no_note():
    row = _gate([0.4] * 10, [0.2] * 10, runs=5)
    assert (row["delta"]["lo"] > 0, row["p"] < 0.05, row["interval_p_disagree"]) == (True, True, False)
    assert _reading_notes([{**row, "p_holm": None}], 1) == []
    assert _interval_note({**row, "p_holm": None}, 0.05) is None


def _truth(base: float, effect: float, sd: float = 1.5) -> float:
    z0, xs = math.log(base / (1 - base)), [i * 0.001 for i in range(-8000, 8001)]
    w = [math.exp(-x * x / 2) for x in xs]
    return sum(wi * (1 / (1 + math.exp(-(z0 + sd * x + effect))) - 1 / (1 + math.exp(-(z0 + sd * x))))
               for wi, x in zip(w, xs, strict=True)) / sum(w)


def test_a_gate_row_in_thirds_covers_95_percent_where_the_inversion_did_not():
    # #2118's worst cell of the inversion: 12 tasks near a pass rate of 0.9, 3 runs a task and arm, +1 on the logit
    n, z0, truth, runs = 2000, math.log(0.9 / 0.1), _truth(0.9, 1.0), 3
    covered = 0
    for seed in range(1000, 1000 + n):
        rng, t, c = random.Random(seed), [], []
        for _ in range(12):
            z = z0 + rng.gauss(0, 1.5)
            c.append(sum(rng.random() < 1 / (1 + math.exp(-z)) for _ in range(runs)) / runs)
            t.append(sum(rng.random() < 1 / (1 + math.exp(-(z + 1.0))) for _ in range(runs)) / runs)
        d = _gate(t, c, runs=runs)["delta"]
        covered += (d["lo"] is None or d["lo"] <= truth) and (d["hi"] is None or truth <= d["hi"])
    assert covered / n >= 0.95 - 2 * math.sqrt(0.95 * 0.05 / n), covered / n
