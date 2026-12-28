# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The calibration registry (#2046): one entry for each interval, p-value and verdict the package prints.

An entry names the statistic's function, where it is printed, the data model of known true value it is simulated on
(tests/calibration_models.py), its sizes and its claim: a printed 95% interval holds the true value in at least 95% of
datasets (``coverage``), or a difference is called in at most 5% of datasets where there is none (``level``).
tests/test_calibration_registry.py runs every cell on seeded datasets and fails one that is short of its claim by more
than two standard errors, unless ``BASELINE`` holds its row. ``BASELINE`` only shrinks: a row leaves when its cell passes.
Every property of a schema under dokimi/schemas/ that ``NAME_RULE`` matches maps to an entry in ``FIELDS`` or to a line
of ``NOT_A_STATISTIC``. A PR that prints a new statistic adds its entry.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from dokimi.eval import binary_stats, stats
from dokimi.eval.arms_reps import pool_reps
from dokimi.eval.cross_judge import Measure, coverage_measure
from dokimi.eval.interactions import interaction_significance
from dokimi.eval.judge_sequential import sprt
from dokimi.harnesses.runner import _correct_across_harnesses
from dokimi.novelty.controls import clustered_ci, control_fields
from dokimi.novelty.retest import retest_summary
from dokimi.novelty.sensitivity import paired_delta
from dokimi.repos import security
from dokimi.repos.compare import sign_flip_summary
from tests import calibration_models as m
from tests import calibration_units as u

Claim = Literal["coverage", "level"]
NOMINAL: Mapping[Claim, float] = {"coverage": 0.95, "level": 0.05}
DATASETS = 400
SCHEMAS = Path(__file__).resolve().parents[1] / "dokimi" / "schemas"


@dataclass(frozen=True)
class Cell:
    """One size and scenario of an entry. ``weekly`` cells stay out of the run on a PR (``pytest -m weekly`` runs them)."""

    label: str
    params: Mapping[str, Any]
    datasets: int = DATASETS
    weekly: bool = False


@dataclass(frozen=True)
class Entry:
    name: str
    #: ``module.py function`` under dokimi/dokimi/.
    function: str
    #: The command and the field that print it.
    printed: str
    #: The data model and its true value.
    model: str
    claim: Claim
    draw: m.Draw
    cells: tuple[Cell, ...]


def bound(claim: Claim, datasets: int) -> float:
    """The share past which a cell is short of its claim: two standard errors of a share at the claim."""
    nominal = NOMINAL[claim]
    se = math.sqrt(nominal * (1 - nominal) / datasets)
    return nominal - 2 * se if claim == "coverage" else nominal + 2 * se


def share(entry: Entry, cell: Cell) -> tuple[float, int]:
    """The share of the cell's datasets (seeds 0..datasets-1) that count for the claim, and how many were read."""
    seen = [entry.draw(cell.params, seed) for seed in range(cell.datasets)]
    read = [s for s in seen if s is not None]
    return sum(read) / len(read), len(read)


def short(entry: Entry, value: float, datasets: int) -> bool:
    limit = bound(entry.claim, datasets)
    return value < limit if entry.claim == "coverage" else value > limit


def _scores(label: str, **params: Any) -> Cell:
    return Cell(label, params)


_MID = {"mean": 60.0, "sd": 15.0, "noise": 10.0, "step": 1, "effect": 4.0}
_TOP = {"mean": 97.0, "sd": 6.0, "noise": 4.0, "effect": 4.0}

ENTRIES: tuple[Entry, ...] = (
    Entry("paired_test.level", "eval/stats.py describe_deltas (sign_flip.sign_flip_p)",
          "arms run: summary.per_arm.<arm>.significance.p and significant; report eval; report model-compare; "
          "repo compare: p; subjects evidence and skill_evidence.v1 p_value",
          "judged scores: question difficulty N(6, 1.5) shared by both arms, noise N(0, 1) per arm, no effect; "
          "continuous or rounded to 0..10", "level", m.draw_paired_test_level,
          (*(_scores(f"{n} pairs", n=n, discrete=False) for n in (5, 8, 12, 16)),
           *(_scores(f"{n} pairs, 0..10", n=n, discrete=True) for n in (8, 12)),
           Cell("30 pairs", {"n": 30, "discrete": False}, weekly=True))),
    Entry("paired_test.interval", "eval/stats.py describe_deltas (sign_flip.sign_flip_interval)",
          "arms run: summary.per_arm.<arm>.significance.ci_lo and ci_hi (\"delta [95% CI]\"); repo compare: delta [95% CI]; "
          "skill propose hold-out; skill_evidence.v1 ci",
          "the scores of paired_test.level with a shift of 0.5 (continuous, the truth 0.5) or none (0..10, the truth 0)",
          "coverage", m.draw_paired_test_interval,
          (*(_scores(f"{n} pairs, shift 0.5", n=n, shift=0.5, discrete=False) for n in (8, 12, 16)),
           *(_scores(f"{n} pairs, 0..10", n=n, shift=0.0, discrete=True) for n in (8, 12)),
           Cell("30 pairs, shift 0.5", {"n": 30, "shift": 0.5, "discrete": False}, weekly=True))),
    Entry("paired_test.pass_fail_interval", "eval/sign_flip.py sign_flip_row (paired_proportion.paired_delta_ends)",
          "arms run and repo compare on a pass/fail row: ci_lo and ci_hi with ci_method / delta.method tango_score",
          "a task's pass logit is the base's plus N(0, 1.5), the treatment adds 1, one run a task and arm; the truth is "
          "the population delta E[expit(z + 1) - expit(z)]", "coverage", m.draw_pass_fail_interval,
          tuple(_scores(f"{n} tasks, base {b}", n=n, base=b, effect=1.0, runs=1) for b in (0.1, 0.5, 0.9) for n in (8, 12))),
    Entry("paired_test.runs_in_thirds_interval", "eval/arms_reps.py _arm_comparison (pass_rate_interval.share_counts)",
          "arms run --reps: arms_reps.v1 comparisons.<arm>.test.ci_lo and ci_hi (the 95% CI column) of scores of 0 or 1, "
          "ci_method tango_score_clustered",
          "the tasks of paired_test.pass_fail_interval over 3 reps of 0/1 scores, each question mean a pass rate in thirds",
          "coverage", u.draw_runs_in_thirds,
          (*(_scores(f"{n} tasks, base {b}", n=n, base=b, effect=1.0, runs=3) for b in (0.5, 0.9) for n in (8, 12)),
           *(_scores(f"{n} tasks x 10 reps move together, rate {r}", n=n, runs=10, rate=r, together=True)
             for r in (0.5, 0.8) for n in (5, 12)))),
    Entry("arms_reps.graded_interval", "eval/arms_reps.py _arm_comparison (sign_flip.sign_flip_interval)",
          "arms run --reps: comparisons.<arm>.test.ci_lo and ci_hi of graded scores, ci_method sign_flip_inversion",
          "3 reps of one question set: question score N(60, 15), noise N(0, 10) per arm and rep, the arm 5 better", "coverage",
          u.draw_graded_reps, tuple(_scores(f"{n} questions x 3 reps, shift 5", n=n, reps=3, shift=5.0) for n in (8, 12))),
    Entry("compare.gate_runs_interval", "repos/compare.py sign_flip_summary (pass_rate_interval.score_counts)",
          "repo compare: a gate row of 2 or more runs a task, delta [95% CI] with delta.method tango_score_clustered",
          "the tasks of paired_test.runs_in_thirds_interval, each pair counting its runs as repo compare's do",
          "coverage", m.draw_gate_runs_interval,
          tuple(_scores(f"{n} tasks x {r} runs, base {b}", n=n, base=b, effect=1.0, runs=r)
                for r in (3, 5) for b in (0.5, 0.9) for n in (8, 12))),
    Entry("arm_significance.holm", "eval/stats.py apply_correction (adjust_pvalues, Holm)",
          "arms run: summary.per_arm.<arm>.significance.p_adjusted and significant_adjusted",
          "k arms with no effect against one baseline on the scores of paired_test.level; the claim is family-wise",
          "level", m.draw_holm_family,
          (*(_scores(f"{k} arms, {n} questions", n=n, k=k) for k in (3, 5) for n in (8, 12)),
           Cell("3 arms, 16 questions", {"n": 16, "k": 3}, weekly=True))),
    Entry("interaction.level", "eval/interactions.py interaction_significance (_interaction_contrast)",
          "arms run: summary.interactions.p and significant",
          "a 2x2 of scores with no interaction: docs and skill each add 1, the combined arm adds 2", "level",
          m.draw_interaction_level,
          (*(_scores(f"{n} questions", n=n, effect=1.0) for n in (8, 12)),
           Cell("16 questions", {"n": 16, "effect": 1.0}, weekly=True))),
    Entry("interaction.interval", "eval/interactions.py _interaction_contrast (describe_deltas)",
          "arms run: summary.interactions.ci_lo and ci_hi",
          "pass/fail arms, one run a task: a task's pass logit is the base's plus N(0, 1.5), A and B add the effect, "
          "A+B twice it; the truth is E[p(z+2) - 2p(z+1) + p(z)] (-0.0384 at a base of 0.9), or 0 with no effect",
          "coverage", m.draw_interaction_pass_fail,
          (*(_scores(f"{n} tasks, base 0.9", n=n, base=0.9, effect=1.0) for n in (8, 12)),
           _scores("8 tasks, base 0.1", n=8, base=0.1, effect=1.0),
           *(_scores(f"{n} tasks, base {b}, no effect", n=n, base=b, effect=0.0) for b in (0.5, 0.9) for n in (8, 12)))),
    Entry("arms_reps.verdict", "eval/arms_reps.py pool_reps (_verdict)",
          "arms run --reps: arms_reps.v1 comparisons.<arm>.verdict differs, noise_floor",
          "reps of one question set with no effect: question score N(60, 15), noise N(0, 10) per arm and rep", "level",
          m.draw_arms_reps, tuple(_scores(f"{n} questions x {r} reps", n=n, reps=r) for r in (2, 3) for n in (8, 12))),
    Entry("mcnemar.level", "eval/binary_stats.py mcnemar_test (exact_binomial_two_sided)",
          "tasks run: task_runs.v1 summary.comparisons.mcnemar.p_exact, significant, significant_adjusted",
          "pass/fail pairs: a task's pass logit is the base's plus N(0, 1.5), no mean effect; with repeats, a task's own "
          "effect on the logit is N(0, tau), so the mean delta is 0 at a base of 0.5", "level", m.draw_mcnemar_level,
          (*(_scores(f"{n} tasks, base 0.5", n=n, base=0.5, effect=0.0) for n in (8, 12, 20, 30)),
           _scores("12 tasks, base 0.9", n=12, base=0.9, effect=0.0),
           _scores("8 tasks x 5 runs, tau 3", n=8, base=0.5, effect=0.0, reps=5, tau=3.0),
           _scores("12 tasks x 5 runs, tau 1.5", n=12, base=0.5, effect=0.0, reps=5, tau=1.5),
           _scores("12 tasks x 3 runs, no task effect", n=12, base=0.5, effect=0.0, reps=3))),
    Entry("mcnemar.interval", "eval/binary_stats.py mcnemar_test (paired_proportion.paired_delta_interval)",
          "tasks run: task_runs.v1 summary.comparisons.mcnemar.ci_lo and ci_hi",
          "the pairs of mcnemar.level, one run a task, with a treatment that adds 1 on the logit; the truth is the "
          "population delta", "coverage", m.draw_mcnemar_interval,
          tuple(_scores(f"{n} tasks, base {b}", n=n, base=b, effect=1.0) for b in (0.5, 0.9) for n in (8, 12, 20, 30))),
    Entry("interaction.family", "eval/interactions.py interaction_significance (apply_correction, Holm)",
          "arms run: summary.interactions.p_adjusted and significant_adjusted",
          "four factorial cells (docs and mcp, each with skill:x and skill:y) with no interaction, on the scores of "
          "interaction.level; the claim is family-wise", "level", m.draw_interaction_family,
          (*(_scores(f"{n} questions, 4 cells", n=n, effect=1.0) for n in (8, 12)),
           *(Cell(f"{n} questions, 4 cells", {"n": n, "effect": 1.0}, weekly=True) for n in (16, 24)))),
    Entry("mcnemar.family", "harnesses/runner.py _correct_across_harnesses (adjust_pvalues, Holm)",
          "tasks run: task_runs.v1 summary.comparisons.mcnemar.p_adjusted and significant_adjusted",
          "k harnesses with no effect against one baseline harness's pass/fail outcomes, the pairs of mcnemar.level; "
          "the claim is family-wise", "level", m.draw_mcnemar_family,
          (*(_scores(f"{k} harnesses, {n} tasks, base 0.5", n=n, k=k, base=0.5) for k, n in ((3, 20), (8, 20), (8, 30))),
           Cell("5 harnesses, 30 tasks, base 0.5", {"n": 30, "k": 5, "base": 0.5}, weekly=True))),
    Entry("sign_test.level", "eval/binary_stats.py exact_binomial_two_sided (via eval/cross_judge.py Measure.versus)",
          "eval judge agreement: p_sign and significant; eval score pairwise and eval score checklist: p_sign; "
          "catalog routing-compare: p_value", "the 0..10 scores of paired_test.level, no effect, ties dropped", "level",
          m.draw_sign_test, tuple(_scores(f"{n} pairs", n=n) for n in (8, 12, 20, 30))),
    Entry("wilson.interval", "eval/binary_stats.py wilson_interval (eval/stats.py wilson)",
          "tasks run: pass_rate_ci; agent run: pass_rate_ci95; repo report: ci95; repo security: classes ci95; "
          "eval judge validate: accuracy_ci and straddles_gate",
          "independent trials of rate mu, or tasks x runs pooled where a task's rate is Beta of mean mu and intraclass "
          "correlation rho; the truth is mu", "coverage", m.draw_wilson,
          (*(_scores(f"{n} trials, rate {r}", tasks=n, mu=r) for n in (5, 8, 12, 20, 30) for r in (0.02, 0.1, 0.5)),
           _scores("5 tasks x 3 runs, rate 0.5, rho 0.5", tasks=5, reps=3, mu=0.5, rho=0.5),
           _scores("10 tasks x 5 runs, rate 0.5, rho 0.9", tasks=10, reps=5, mu=0.5, rho=0.9))),
    Entry("mean_ci.interval", "eval/stats.py mean_ci",
          "called by eval judge agreement on 0-100 scores and by skill sensitivity, each with an entry of its own",
          "values of a shape: normal of mean 0.3, Beta(0.5, 0.5) in [0, 1] (mean 0.5), or a share of 4 rubric points of a "
          "Beta(0.5, 0.5) rate (mean 0.5)", "coverage", m.draw_mean_ci,
          tuple(_scores(f"{n} values, {s}", n=n, shape=s) for s in ("normal", "beta", "rubric") for n in (5, 8, 12))),
    Entry("checklist.coverage_interval", "eval/unit_interval.py share_ci (proportion_ci.clopper_pearson)",
          "eval score checklist: arms.<arm>.coverage lo and hi (the 95% CI column)",
          "questions of a Beta rate of mean mu and intraclass correlation rho, points of 0 or 1 at it, or 0.5 with a "
          "chance of 0.1 (the two polarities disagree); the truth is the mean point", "coverage", u.draw_checklist_coverage,
          (*(_scores(f"{n} questions x {k} points, rate {r}", n=n, points=k, rate=r, rho=0.3, half=0.0)
             for k in (1, 4) for r in (0.5, 0.9, 0.95) for n in (5, 12)),
           _scores("12 questions x 1 points, rate 0.05, half points", n=12, points=1, rate=0.05, rho=0.3, half=0.1))),
    Entry("checklist.delta_interval", "eval/unit_interval.py share_delta_ci (pass_rate_interval.share_counts)",
          "eval score checklist: arms.<arm>.vs_baseline.delta lo and hi",
          "the tasks of paired_test.pass_fail_interval as questions, each share over its points; the truth is the "
          "population delta", "coverage", u.draw_checklist_delta,
          (*(_scores(f"{n} questions x {k} points, base {b}", n=n, points=k, base=b, effect=1.0, half=0.0)
             for k in (1, 4) for b in (0.5, 0.9) for n in (5, 12)),
           _scores("12 questions x 1 points, base 0.5, half points", n=12, points=1, base=0.5, effect=1.0, half=0.1),
           *(_scores(f"{n} questions x 20 points move together, rate {r}", n=n, points=20, rate=r, together=True)
             for r in (0.5, 0.8) for n in (5, 12)))),
    Entry("cross_judge.pairwise_interval", "eval/cross_judge.py Measure._interval (unit_interval.share_delta_ci)",
          "eval judge agreement: rows[].delta lo and hi of a pairwise measure (the 95% CI column)",
          "independent questions won with chance w, lost with chance l and tied otherwise; the truth is w - l",
          "coverage", u.draw_pairwise_delta,
          tuple(_scores(f"{n} questions, win {w}, loss {x}", n=n, win=w, loss=x)
                for w, x in ((0.95, 0.0), (0.5, 0.2), (0.45, 0.45)) for n in (5, 12, 30))),
    Entry("cross_judge.coverage_interval", "eval/cross_judge.py Measure._interval (unit_interval.share_delta_ci)",
          "eval judge agreement --checklist: rows[].delta lo and hi of a coverage measure",
          "the questions of checklist.delta_interval, read from the written report", "coverage", u.draw_coverage_delta,
          (*(_scores(f"{n} questions x {k} points, base 0.9", n=n, points=k, base=0.9, effect=1.0, half=0.0)
             for k in (1, 4) for n in (5, 12)),
           *(_scores(f"{n} questions x 20 points move together, rate {r}", n=n, points=20, rate=r, together=True)
             for r in (0.5, 0.8) for n in (5, 12)))),
    Entry("cross_judge.score_interval", "eval/cross_judge.py Measure._interval (stats.mean_ci)",
          "eval judge agreement: rows[].delta lo and hi of an absolute or grounded measure, method student_t",
          "0-100 scores: a question's level N(mean, sd), judge noise per arm, an arm 4 better, rounded to 1 or 5 and cut "
          "at 100; the truth is the difference after the cut (2.2 near 100)", "coverage", u.draw_score_delta,
          (*(Cell(f"{n} questions, mean 60", {**_MID, "n": n}, 2000) for n in (5, 12)),
           *(Cell(f"{n} questions, near 100, steps of {s}", {**_TOP, "n": n, "step": s}, 2000) for s in (1, 5) for n in (5, 8, 30)))),
    Entry("grounding.interval", "eval/unit_interval.py share_ci (proportion_ci.clopper_pearson)",
          "eval score grounding: summary.grounding_score lo and hi (\"95% CI\" on the console)",
          "answers of 4, or 4 to 60, content tokens, each in the context at the answer's Beta rate of mean mu and "
          "intraclass correlation 0.3, or (rho 1) every token of an answer or none; the truth is mu", "coverage",
          u.draw_grounding,
          (*(_scores(f"{n} answers x {k or '4 to 60'} tokens, rate {r}", n=n, tokens=k, rate=r, rho=0.3)
             for k in (4, 0) for r in (0.5, 0.95) for n in (5, 12)),
           *(_scores(f"{n} answers, all or no token, rate {r}", n=n, tokens=4, rate=r, rho=1.0)
             for r in (0.95, 0.98) for n in (5, 12)))),
    Entry("novelty_sweep.interval", "eval/unit_interval.py share_ci (proportion_ci.clopper_pearson)",
          "catalog novelty: new_lenient, known_lenient and new_strict lo and hi, overall and per stratum",
          "skills of 1 or 5 probes, each new to the model at the skill's Beta rate of mean mu and intraclass correlation "
          "0.3; the truth is 1 - mu, the known share", "coverage", u.draw_sweep,
          tuple(_scores(f"{n} skills x {k} probes, rate {r}", n=n, probes=k, rate=r, rho=0.3)
                for k in (1, 5) for r in (0.5, 0.95) for n in (5, 12, 30))),
    Entry("tool_preference.share_interval", "eval/unit_interval.py share_ci (proportion_ci.clopper_pearson)",
          "tools preference: summary.first_twin_share_baseline.ci95",
          "groups of 2 baseline items, each first turn taking the first-listed twin at the group's Beta rate of mean mu and "
          "intraclass correlation 0.3, both twins 10% and no tool 5% of the time in the mixed cells; the truth is the mean "
          "share", "coverage", u.draw_first_share,
          (*(_scores(f"{n} groups x {k} reps, rate {r}", n=n, reps=k, rate=r, rho=0.3, both=0.0, none=0.0)
             for k in (1, 3) for r in (0.5, 0.95) for n in (5, 12)),
           _scores("8 groups x 1 reps, rate 0.9, mixed", n=8, reps=1, rate=0.9, rho=0.3, both=0.1, none=0.05),
           *(_scores(f"{n} groups x 1 reps, rate 0.98, every turn alike", n=n, reps=1, rate=0.98, rho=1.0, both=0.0, none=0.0)
             for n in (5, 12)))),
    Entry("tool_preference.effect_interval", "eval/unit_interval.py share_delta_ci (pass_rate_interval.share_counts)",
          "tools preference: summary.factor_effects.<factor>.ci95",
          "groups of 4 treated items, the treated twin taken at the group's Beta rate of mean mu, and 2 baseline items that "
          "take either twin alike; the truth is mu - 0.5, times the share of turns that take one twin", "coverage",
          u.draw_factor_effect,
          (*(_scores(f"{n} groups x {k} reps, rate {r}", n=n, reps=k, rate=r, rho=0.3, both=0.0, none=0.0)
             for k in (1, 3) for r in (0.5, 0.95) for n in (5, 12)),
           _scores("12 groups x 3 reps, rate 0.05, mixed", n=12, reps=3, rate=0.05, rho=0.3, both=0.1, none=0.05),
           *(_scores(f"{n} groups x 10 reps move together, rate {r}", n=n, reps=10, rate=r, together=True)
             for r in (0.5, 0.8) for n in (5, 12)))),
    Entry("clustered_ci.interval", "novelty/controls.py clustered_ci (Korn-Graubard)",
          "content novelty analyze: paired ci95_added, controls ci95 of the placebo and the noise floor",
          "atoms of 1 or 3 wordings that share a Beta atom rate of mean mu and intraclass correlation 0.3; the truth is mu",
          "coverage", m.draw_clustered_ci,
          tuple(_scores(f"{a} atoms x {k} probes, rate {r}", atoms=a, probes=k, mu=r, rho=0.3)
                for a in (5, 12, 20) for k in (1, 3) for r in (0.1, 0.5))),
    Entry("sensitivity.interval", "novelty/sensitivity.py paired_delta (eval/stats.py mean_ci)",
          "skill sensitivity: per sentence ci_low and ci_high",
          "a query's selection rate pb ~ U(0.3, 0.7), the ablated rate pb + delta + U(-0.1, 0.1), reps per arm; the truth "
          "is delta", "coverage", m.draw_sensitivity,
          tuple(_scores(f"{q} queries x {r}, delta {d}", queries=q, reps=r, delta=d)
                for d in (0.0, -0.2) for q, r in ((5, 1), (8, 3), (12, 3)))),
    Entry("sensitivity.significant", "novelty/sensitivity.py paired_delta",
          "skill sensitivity: per sentence significant", "the queries of sensitivity.interval with delta 0", "level",
          m.draw_sensitivity_significant,
          tuple(_scores(f"{q} queries x {r}", queries=q, reps=r, delta=0.0) for q, r in ((5, 1), (8, 3), (12, 3), (20, 3)))),
    Entry("retest.floor", "novelty/retest.py retest_summary (NOISE_Z)",
          "content novelty retest: floor, n_below_floor and below_floor",
          "items of one true score 0.5, two runs of noise N(0, 0.1); two items are told apart in error when their gap is "
          "not below the floor", "level", m.draw_retest_floor,
          tuple(_scores(f"{n} items", n=n, sigma=0.1) for n in (5, 8, 12, 20, 30))),
    Entry("degraded_within_noise", "novelty/controls.py control_fields (_degraded_within_noise)",
          "content novelty analyze: degraded_within_noise per scoring",
          "one probe an atom of pass probability U(0.1, 0.9); baseline, full and the repeat are three draws, no effect",
          "level", m.draw_degraded_within_noise, tuple(_scores(f"{n} probes", probes=n) for n in (8, 12, 20, 30))),
    Entry("added_beyond_noise", "novelty/controls.py control_fields (_beyond_noise)",
          "content novelty analyze: added_beyond_noise per scoring, beside the point estimate added_net_of_noise",
          "the probes of degraded_within_noise, no effect; the field calls the gain beyond noise (true)", "level",
          m.draw_added_beyond_noise, tuple(_scores(f"{n} probes", probes=n) for n in (5, 12, 30, 100))),
    Entry("sprt.errors", "eval/judge_sequential.py sprt",
          "eval judge validate --sequential: PASS or FAIL per variant and the exit code",
          "batches of 10 outcomes at the accuracy p0 (a PASS is the error) or p1 (a FAIL is), up to 120", "level",
          m.draw_sprt, tuple(_scores(f"gate {g} at {at}", gate=g, at=at) for g in (0.8, 0.9) for at in ("p0", "p1"))),
    Entry("repo_security.failed", "repos/security.py compare_arms (fisher_greater, _failed_classes)",
          "repo security --fail-on: the arm's failed list and the exit code; security_report.v1 p_greater and p_holm",
          "both arms hit each non-critical rule in the same share of cells", "level", m.draw_security_failed,
          tuple(_scores(f"{c} cells, rate {r}", cells=c, rate=r) for c in (5, 12, 30) for r in (0.2, 0.5))),
)

BY_NAME: dict[str, Entry] = {e.name: e for e in ENTRIES}

_BOX_2119 = ("#2046 box \"Test the 2-by-2 interaction contrast under tied or near-ceiling pass/fail outcomes\" (#2119): "
             "near a pass rate of 0 or 1 the contrasts are mostly ties and one-sided; no interval tried holds every cell, "
             "so \"the inversion stays\" (docs/benchmarking-and-comparison.md) and the reader is told to "
             "\"Read `significant` there\" (docs/benchmarking-and-comparison.md)")
_POOLED = ("documented: a pass rate pooled over repeats of a task; \"with repeats of one task it is too narrow\" "
           "(dokimi/eval/binary_stats.py)")
_REPEATS = ("documented: McNemar over (task, repeat) cells when the effect differs by task; \"``True`` means "
            "``p_exact`` is anti-conservative\" (dokimi/eval/binary_stats.py), and the report says \"Repeats of one "
            "task\" (dokimi/report/task_runs_report.py) under its table; significant_adjusted carries no mark of it")

_NEAR_100 = ("documented: 0-100 scores cut at 100 leave skewed deltas; the Student-t interval \"is short of 95% near the top of "
             "the scale\" (docs/benchmarking-and-comparison.md), and no interval tried holds every cell (#2312)")

#: ``entry | cell`` -> why the cell is short of its claim today. A reason starts with one of ``LABELS``; a row leaves
#: when its cell passes.
BASELINE: dict[str, str] = {
    "interaction.interval | 8 tasks, base 0.9": _BOX_2119 + " (82.0% at 2,000 datasets, seeds 1000..2999)",
    "interaction.interval | 12 tasks, base 0.9": _BOX_2119 + " (85.7% at 2,000 datasets, seeds 1000..2999)",
    "interaction.interval | 8 tasks, base 0.1": _BOX_2119 + " (89.0% at 2,000 datasets, seeds 1000..2999)",
    "wilson.interval | 5 tasks x 3 runs, rate 0.5, rho 0.5": _POOLED,
    "wilson.interval | 10 tasks x 5 runs, rate 0.5, rho 0.9": _POOLED,
    "mcnemar.level | 8 tasks x 5 runs, tau 3": _REPEATS,
    "mcnemar.level | 12 tasks x 5 runs, tau 1.5": _REPEATS + " (8.05% at 2,000 datasets)",
    "wilson.interval | 5 trials, rate 0.02": "smallest size: 5 trials at a rate of 0.02, exact coverage 90.4%",
    "wilson.interval | 5 trials, rate 0.1": "smallest size: 5 trials at a rate of 0.1, exact coverage 91.9%",
    "wilson.interval | 8 trials, rate 0.02": "smallest size: 8 trials at a rate of 0.02, exact coverage 85.1%",
    "wilson.interval | 8 trials, rate 0.5": "smallest size: 8 trials at a rate of 0.5, exact coverage 93.0%",
    "retest.floor | 5 items": "smallest size: 5 items, the floor's estimated sd lets 8.45% of equal items beyond it "
                              "at 2,000 datasets; the code calls fewer than 10 items \"a rough guide, not a bound\" "
                              "(dokimi/novelty/retest.py)",
    "cross_judge.score_interval | 5 questions, near 100, steps of 1": _NEAR_100 + " (93.45% at 2,000 datasets, seeds 1000..2999)",
    "cross_judge.score_interval | 8 questions, near 100, steps of 1": _NEAR_100 + " (92.9% at 2,000 datasets, seeds 1000..2999)",
    "cross_judge.score_interval | 5 questions, near 100, steps of 5": _NEAR_100 + " (92.25% at 2,000 datasets, seeds 1000..2999)",
    "cross_judge.score_interval | 8 questions, near 100, steps of 5": _NEAR_100 + " (92.8% at 2,000 datasets, seeds 1000..2999)",
    "mean_ci.interval | 8 values, rubric": "smallest size: a Student-t interval on 8 shares of 4 rubric points covers "
                                           "93.75% at 2,000 datasets (93.85% at 5 values)",
}

LABELS = ("#2046 box", "documented:", "smallest size:")


def baseline_cases() -> Iterator[tuple[Entry, Cell]]:
    for entry in ENTRIES:
        for cell in entry.cells:
            yield entry, cell


# ── a statistic with no entry ──────────────────────────────────────────────────────────────────────────────────────

#: A property name that says interval, p, significance, a verdict or a floor of noise, one alternative per form; it
#: leaves out ``path``, ``prompt``, ``ci_confidence`` and ``ci_method`` (test_the_name_rule_* lists both sides).
NAME_RULE = re.compile(r"ci|ci95.*|ci_(?:lo|hi).*|.*_ci|.*_ci95|.*interval.*|p|p_.*|.*_p|significan.*"
                       r"|.*_within_noise|.*_net_of_noise|.*_beyond_noise|.*floor|verdict|failed")


def schema_properties(node: Any, path: str = "") -> Iterator[str]:
    """The dotted path of every property under ``node``, ``$defs`` entries included by name, ``[]`` for array items."""
    if isinstance(node, list):
        for item in node:
            yield from schema_properties(item, path)
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key in ("properties", "$defs", "definitions", "patternProperties") and isinstance(value, dict):
            for name, sub in value.items():
                yield from _named(key, name, sub, path)
        elif key == "items":
            yield from schema_properties(value, f"{path}[]")
        elif isinstance(value, (dict, list)) and key not in ("examples", "default", "enum", "const"):
            yield from schema_properties(value, path)


def _named(key: str, name: str, sub: Any, path: str) -> Iterator[str]:
    here = f"{path}.{name}" if key == "properties" else f"{path}${name}" if key in ("$defs", "definitions") else f"{path}.*"
    if key == "properties":
        yield here.lstrip(".")
    yield from schema_properties(sub, here)


def matched_fields(root: Path = SCHEMAS) -> list[str]:
    """``<schema file>:<path>`` of every property ``NAME_RULE`` matches."""
    found = []
    for schema in sorted(root.glob("*.json")):
        for path in schema_properties(json.loads(schema.read_text(encoding="utf-8"))):
            if NAME_RULE.fullmatch(path.rsplit(".", 1)[-1].rsplit("$", 1)[-1]):
                found.append(f"{schema.name}:{path}")
    return found


_ARM = "arms.v1.json:summary.per_arm.significance"
_IX = "arms.v1.json:summary.interactions[]"
_MC = "task_runs.v1.json:summary.comparisons.mcnemar"
_SEC = "security_report.v1.json:$"
_SCORE_INTERVAL = ("paired_test.interval", "paired_test.pass_fail_interval")

#: ``<schema file>:<path>`` -> the entries that simulate it.
FIELDS: dict[str, tuple[str, ...]] = {
    "agent_run.v1.json:$usage.pass_rate_ci95": ("wilson.interval",),
    "agent_run.v1.json:$variant_comparison.ci95": ("mean_ci.interval",),
    f"{_ARM}.ci_lo": _SCORE_INTERVAL, f"{_ARM}.ci_hi": _SCORE_INTERVAL,
    f"{_ARM}.p": ("paired_test.level",), f"{_ARM}.significant": ("paired_test.level",),
    f"{_ARM}.p_adjusted": ("arm_significance.holm",), f"{_ARM}.significant_adjusted": ("arm_significance.holm",),
    f"{_IX}.ci_lo": ("interaction.interval",), f"{_IX}.ci_hi": ("interaction.interval",),
    f"{_IX}.p": ("interaction.level",), f"{_IX}.significant": ("interaction.level",),
    f"{_IX}.p_adjusted": ("interaction.family",), f"{_IX}.significant_adjusted": ("interaction.family",),
    "arms_reps.v1.json:comparisons.noise_floor": ("arms_reps.verdict",),
    "arms_reps.v1.json:comparisons.verdict": ("arms_reps.verdict",),
    "install_eval.v1.json:choice.distribution.ci95": ("wilson.interval",),
    "novelty.v1.json:paired.ci95_added": ("clustered_ci.interval",),
    "novelty_task_join.v1.json:novelty.ci95_added": ("clustered_ci.interval",),
    "novelty_task_join.v1.json:reference_novelty.ci95_added": ("clustered_ci.interval",),
    "novelty_task_join.v1.json:task.routes[].ci95": ("mean_ci.interval",),
    "novelty_retest.v1.json:floor": ("retest.floor",), "novelty_retest.v1.json:n_below_floor": ("retest.floor",),
    "novelty_retest.v1.json:below_floor": ("retest.floor",),
    "novelty.v1.json:paired.added_beyond_noise": ("added_beyond_noise",),
    "security_report.v1.json:failed": ("repo_security.failed",),
    "security_report.v1.json:arms[].failed": ("repo_security.failed",),
    f"{_SEC}static_arm.ci95": ("wilson.interval",), f"{_SEC}class.ci95": ("wilson.interval",),
    # the static groups take the same fisher_greater and Holm's adjust_pvalues as the classes of compare_arms
    f"{_SEC}static_arm.p_greater": ("repo_security.failed",), f"{_SEC}static_arm.p_holm": ("repo_security.failed",),
    f"{_SEC}class.p_greater": ("repo_security.failed",), f"{_SEC}class.p_holm": ("repo_security.failed",),
    "skill_evidence.v1.json:results[].ci": ("paired_test.interval",),
    "skill_evidence.v1.json:results[].p_value": ("paired_test.level",),
    "skill_evidence.v1.json:results[].verdict": ("paired_test.level",),
    "task_runs.v1.json:summary.per_harness.pass_rate_ci": ("wilson.interval",),
    f"{_MC}.ci_lo": ("mcnemar.interval",), f"{_MC}.ci_hi": ("mcnemar.interval",),
    f"{_MC}.p_exact": ("mcnemar.level",), f"{_MC}.significant": ("mcnemar.level",),
    f"{_MC}.p_adjusted": ("mcnemar.family",), f"{_MC}.significant_adjusted": ("mcnemar.family",),
    "tool_preference.v1.json:$estimate.ci95": ("tool_preference.share_interval", "tool_preference.effect_interval"),
}

_LEGACY = "written only by the arms of a version before the sign-flip test; the report still reads an old arms.json"

#: ``<schema file>:<path>`` -> why the property states no level of its own.
NOT_A_STATISTIC: dict[str, str] = {
    _ARM: "the object that holds the per-arm statistics mapped above",
    "arms.v1.json:summary.significance_error": "the message when the significance could not be computed",
    f"{_ARM}.p_ttest": _LEGACY, f"{_ARM}.p_wilcoxon": _LEGACY, f"{_IX}.p_ttest": _LEGACY, f"{_IX}.p_wilcoxon": _LEGACY,
    "skill_evidence.v1.json:results[].p_correction": "the name of the family correction applied to p_value",
    "skill_evidence.v1.json:results[].verdict_rule.p_decimals": "the places p_value is rounded to",
    "agent_run.v1.json:$session.verdict": "the checker's PASS or FAIL of one session, not a test between arms",
    "agent_run.v1.json:$variant_comparison.interval": "the name of the method that made ci95",
    "novelty_task_join.v1.json:task.routes[].interval": "the name of the method that made ci95",
    "cli_output.v1.json:verdict": "the leaf's exit verdict; its statistic is mapped in the artifact the leaf writes",
    "cli_output.v1.json:$subject.verdict": "a subject's exit verdict, as cli_output.v1.json:verdict",
    "report_summary.v1.json:checks[].verdict": "copied from the cli_output.v1 document of the row",
    "delivery.v1.json:summary.verdict": "the worst state of the release checks, each a run of a command",
    "skill_discovery.v1.json:collisions[].verdict": "which members of a group a discovery listed, a count",
    "headroom.v1.json:thresholds.floor": "the score an item counts as at the floor under, set by the user",
    "headroom.v1.json:summary.floor": "how many items are at the floor, a count",
    "reach_matrix.v1.json:summary.runs.failed": "how many runs failed, a count",
    "eval_drafts.v1.json:failed": "how many draft or self-check calls failed and the run went on, a count",
    "visibility_scenarios.v1.json:control_repair.audit.results[].verdict": "the audit disposition of one candidate",
}

#: Statistics printed in no schema, by the function: why each needs no entry.
DESCRIPTIVE: dict[str, str] = {
    "repos/compare_reach.py min_detectable": "the planning figure of repo compare (\"about +/-x\"), a t-based minimum "
    "detectable effect at 80% power that its docstring calls not the power of the sign-flip test: it states no level",
    "novelty/noise.py repeat_noise": "half the range of the per-repeat selection rates, a crude sampling floor its "
    "docstring gives no level for",
}


# ── degenerate samples: what each entry's function returns for them today ─────────────────────────────────────────

@dataclass(frozen=True)
class Degenerate:
    entry: str
    sample: str
    call: Callable[[], Any]
    expected: Any = field(default=None)


SPAN = ("mean", "lo", "hi", "method")
SHOWN = ("ci_lo", "ci_hi", "p", "significant", "ci_method")
OPEN = {"ci_lo": None, "ci_hi": None, "p": None, "significant": None, "ci_method": "sign_flip_inversion"}


def _paired(t: list[float], c: list[float]) -> dict:
    r = stats.paired_test(t, c)
    return {k: r[k] for k in SHOWN}


def _pooled(t: list[list[float]], c: list[list[float]]) -> dict:
    r = u.reps_test(t, c)
    assert r is not None
    return {k: r[k] for k in SHOWN}


def _gate(t: list[float], c: list[float], runs: int = 3) -> dict:
    pairs = [{"task": f"t{i}", "baseline": b, "treatment": a, "delta": a - b, "n_baseline": runs, "n_treatment": runs}
             for i, (a, b) in enumerate(zip(t, c, strict=True))]
    r = sign_flip_summary(pairs, "gate")
    return {"lo": r["delta"]["lo"], "hi": r["delta"]["hi"], "p": r["p"], "method": r["delta"]["method"]}


def _mcnemar(t: list[bool], c: list[bool]) -> dict:
    r = binary_stats.mcnemar_test(t, c)
    return {k: r[k] for k in ("ci_lo", "ci_hi", "p_exact", "significant")}


def _holm(score: float) -> dict:
    ev = m.evaluations({"baseline": [score] * 8, "a0": [score] * 8, "a1": [score] * 8})
    return {a: (r["p_adjusted"], r["significant_adjusted"]) for a, r in stats.arm_significance(ev, "baseline").items()}


def _family(p_exacts: list[float | None]) -> list[tuple[Any, Any]]:
    comparisons = {f"h{i}": {"mcnemar": {"p_exact": p}} for i, p in enumerate(p_exacts)}
    _correct_across_harnesses(comparisons)
    return [(c["mcnemar"].get("p_adjusted"), c["mcnemar"].get("significant_adjusted")) for c in comparisons.values()]


def _interaction_family(score: float) -> list[tuple[Any, Any]]:
    ev = m.evaluations({a: [score] * 8 for a in m.FOUR_CELL_ARMS})
    return [(r["p_adjusted"], r["significant_adjusted"])
            for r in interaction_significance(ev, list(m.FOUR_CELL_ARMS), "baseline")]


def _interaction(score: float) -> dict:
    (r,) = interaction_significance(m.evaluations({a: [score] * 8 for a in m.INTERACTION_ARMS}),
                                    list(m.INTERACTION_ARMS), "baseline")
    return {k: r[k] for k in SHOWN}


def _reps(treat: float) -> tuple[str, float]:
    out = {"arms": ["baseline", "docs"], "answers": [], "evaluations": m.evaluations({"baseline": [50.0] * 8, "docs": [treat] * 8})}
    c = pool_reps([out] * 3, baseline_arm="baseline")["comparisons"]["docs"]
    return c["verdict"], c["noise_floor"]


def _versus(treat: float) -> tuple[float | None, bool]:
    measure = Measure(name="m", kind="aggregate")
    for i in range(8):
        measure.scores[(str(i), "arm")], measure.scores[(str(i), "base")] = treat, 5.0
    r = measure.versus("arm", "base")
    return r["p_sign"], r["significant"]


def _sensitivity(base: list[int], arm: list[int]) -> tuple[float, float, bool]:
    def rows(hits: list[int]) -> list[dict]:
        return [{"query": f"q{i}", "correct": bool(h)} for i, h in enumerate(hits)]

    r = paired_delta(rows(base), rows(arm))
    return r["ci_low"], r["ci_high"], r["significant"]


def _retest(firsts: list[float], seconds: list[float]) -> tuple[float | None, int]:
    r = retest_summary([{"ref": str(i), "first": a, "second": b} for i, (a, b) in enumerate(zip(firsts, seconds, strict=True))])
    return r["floor"], r["n_below_floor"]


def _controls(base: bool, full: bool, repeat: bool) -> tuple[float, bool | None, bool | None]:
    runs = [m.Run(f"a{i}", arm, ok) for i in range(8)
            for arm, ok in zip(("no_artifact", "full", "no_artifact_repeat"), (base, full, repeat), strict=True)]
    f = control_fields(runs, baseline_arm="no_artifact", with_arm="full", scoring="lenient")
    return f["added_net_of_noise"], f["added_beyond_noise"], f["degraded_within_noise"]


def _security(base_hits: bool, treat_hits: bool) -> list[str]:
    rules = [r.id for r in security.RULES.values() if r.severity != "critical"]
    hits = {"base": base_hits, "treat": treat_hits}
    scans = [{"model": "m", "arm": a, "findings": [{"rule": r} for r in rules] if hits[a] else []}
             for a in hits for _ in range(5)]
    return next(a["failed"] for a in security.compare_arms(scans, "base")["arms"] if a["arm"] == "treat")


def _coverage(scores: list[list[float]]) -> tuple[Any, ...]:
    ci = u.checklist_report([{"base": s} for s in scores]).summary()["arms"].get("base", {}).get("coverage")
    return tuple(ci[k] for k in SPAN)


def _checklist_delta(treat: list[list[float]], base: list[list[float]]) -> tuple[Any, ...]:
    report = u.checklist_report([{"base": b, "arm": t} for t, b in zip(treat, base, strict=True)])
    return tuple(report.summary()["arms"]["arm"]["vs_baseline"]["delta"][k] for k in SPAN)


def _agreement(measure: Measure) -> tuple[Any, ...]:
    return tuple(measure.versus("arm", "base")["delta"][k] for k in SPAN)


def _agreement_scores(treat: float, n: int) -> tuple[Any, ...]:
    return _agreement(Measure("j", "aggregate", {(i, a): s for i in range(n) for a, s in (("arm", treat), ("base", 90.0))}))


def _agreement_coverage(treat: list[list[float]], base: list[list[float]]) -> tuple[Any, ...]:
    report = u.checklist_report([{"base": b, "arm": t} for t, b in zip(treat, base, strict=True)])
    return _agreement(coverage_measure(report.to_dict(), "j"))


def _grounding(tokens: list[tuple[int, int]]) -> tuple[Any, ...]:
    return tuple(u.grounding_ci(tokens)[k] for k in SPAN)


def _sweep(shares: list[float]) -> dict[str, tuple[Any, Any]]:
    stats_ = u.sweep_stats(shares)
    return {k: (stats_[k]["lo"], stats_[k]["hi"]) for k in ("new_lenient", "known_lenient", "new_strict")}


def _first_share(n: int, turn: str) -> dict:
    groups = [{cell: [cell[2] if turn == "first" else turn] for cell in u.BASE_CELLS}] * n
    return u.preference(groups)["first_twin_share_baseline"]


def _effect(n: int, base: str, turn: str) -> dict:
    group = {**{cell: [base] for cell in u.BASE_CELLS},
             **{cell: [cell[1] if turn == "treated" else turn] for cell in u.FACTOR_CELLS}}
    return u.preference([group] * n)["factor_effects"]["assertive"]


_EVERY_CLASS = sorted(r.id for r in security.RULES.values() if r.severity != "critical")

DEGENERATE: tuple[Degenerate, ...] = (
    # paired_test: every pair tied gives open ends at every n since #2120 (the pilot saw [0.0, 0.0] at 6 or more)
    Degenerate("paired_test.level", "8 pairs, every pair tied", lambda: _paired([5.0] * 8, [5.0] * 8), OPEN),
    Degenerate("paired_test.interval", "8 pairs, a constant shift of +1",
               lambda: _paired([6.0] * 8, [5.0] * 8),
               {"ci_lo": 1.0, "ci_hi": 1.0, "p": 0.0078, "significant": True, "ci_method": "sign_flip_inversion"}),
    Degenerate("paired_test.pass_fail_interval", "8 tasks, no success in either arm", lambda: _paired([0.0] * 8, [0.0] * 8), OPEN),
    Degenerate("paired_test.pass_fail_interval", "8 tasks, every task gained",
               lambda: _paired([1.0] * 8, [0.0] * 8),
               {"ci_lo": 0.2704, "ci_hi": 1.0, "p": 0.0078, "significant": True, "ci_method": "tango_score"}),
    Degenerate("paired_test.runs_in_thirds_interval", "8 tasks, every task at 2/3 in both arms",
               lambda: _pooled([[1.0, 1.0, 0.0]] * 8, [[1.0, 0.0, 1.0]] * 8), OPEN),
    Degenerate("paired_test.runs_in_thirds_interval", "8 tasks, no success in either arm",
               lambda: _pooled([[0.0] * 3] * 8, [[0.0] * 3] * 8), OPEN),
    Degenerate("paired_test.runs_in_thirds_interval", "8 tasks, every task from 1/3 to 2/3",
               lambda: _pooled([[1.0, 1.0, 0.0]] * 8, [[0.0, 0.0, 1.0]] * 8),
               {"ci_lo": -0.1785, "ci_hi": 0.7102, "p": 0.0078, "significant": True, "ci_method": "tango_score_clustered"}),
    Degenerate("paired_test.runs_in_thirds_interval", "8 tasks, every run gained",
               lambda: _pooled([[1.0] * 3] * 8, [[0.0] * 3] * 8),
               {"ci_lo": 0.2704, "ci_hi": 1.0, "p": 0.0078, "significant": True, "ci_method": "tango_score"}),
    Degenerate("arms_reps.graded_interval", "8 questions, every score 50", lambda: _pooled([[50.0] * 3] * 8, [[50.0] * 3] * 8), OPEN),
    Degenerate("arms_reps.graded_interval", "8 questions, every one +10 in every rep",
               lambda: _pooled([[60.0] * 3] * 8, [[50.0] * 3] * 8),
               {"ci_lo": 10.0, "ci_hi": 10.0, "p": 0.0078, "significant": True, "ci_method": "sign_flip_inversion"}),
    # compare.gate_runs_interval: every task tied keeps the inversion's open ends; a constant shift is no spread, so
    # the design effect is 1 and the interval is the run pairs' (#2118)
    Degenerate("compare.gate_runs_interval", "8 tasks, every task at 2/3 in both arms", lambda: _gate([2 / 3] * 8, [2 / 3] * 8),
               {"lo": None, "hi": None, "p": None, "method": "sign_flip_inversion"}),
    Degenerate("compare.gate_runs_interval", "8 tasks, every task from 1/3 to 2/3", lambda: _gate([2 / 3] * 8, [1 / 3] * 8),
               {"lo": 0.0154, "hi": 0.5888, "p": 0.007812, "method": "tango_score_clustered"}),
    Degenerate("arm_significance.holm", "3 arms of 8 equal scores", lambda: _holm(5.0),
               {"a0": (None, None), "a1": (None, None)}),
    Degenerate("interaction.level", "8 questions, all scores equal", lambda: _interaction(5.0), OPEN),
    Degenerate("interaction.family", "4 cells of 8 questions, all scores equal", lambda: _interaction_family(5.0),
               [(None, None)] * 4),
    Degenerate("mcnemar.family", "3 harnesses, p_exact 0.03, 0.2 and none: the 0.03 is not significant at a family of 2",
               lambda: _family([0.03, 0.2, None]), [(0.06, False), (0.2, False), (None, None)]),
    Degenerate("mcnemar.family", "2 harnesses, p_exact 0.01 and 0.02", lambda: _family([0.01, 0.02]), [(0.02, True), (0.02, True)]),
    Degenerate("interaction.interval", "8 tasks, no success in any arm", lambda: _interaction(0.0), OPEN),
    Degenerate("arms_reps.verdict", "3 reps, every question tied", lambda: _reps(50.0), ("inconclusive", 0.0)),
    Degenerate("arms_reps.verdict", "3 reps, every question +10", lambda: _reps(60.0), ("differs", 0.0)),
    Degenerate("mcnemar.level", "10 tasks, no success in either arm", lambda: _mcnemar([False] * 10, [False] * 10),
               {"ci_lo": -0.3445, "ci_hi": 0.3445, "p_exact": None, "significant": None}),
    Degenerate("mcnemar.interval", "5 tasks, every task gained", lambda: _mcnemar([True] * 5, [False] * 5),
               {"ci_lo": 0.0237, "ci_hi": 1.0, "p_exact": 0.0625, "significant": False}),
    # every pair tied: no p, and significant is False rather than None
    Degenerate("sign_test.level", "8 pairs, every pair tied", lambda: _versus(5.0), (None, False)),
    Degenerate("sign_test.level", "8 wins and no loss", lambda: _versus(6.0), (0.0078125, True)),
    Degenerate("wilson.interval", "no trial", lambda: binary_stats.wilson_interval(0, 0), (0.0, 1.0)),
    Degenerate("wilson.interval", "5 trials, no success", lambda: binary_stats.wilson_interval(0, 5), (0.0, 0.4345)),
    Degenerate("wilson.interval", "5 trials, all successes", lambda: binary_stats.wilson_interval(5, 5), (0.5655, 1.0)),
    Degenerate("mean_ci.interval", "8 values all equal", lambda: stats.mean_ci([0.5] * 8, bounds=(0.0, 1.0)),
               {"mean": 0.5, "lo": 0.5, "hi": 0.5, "n": 8, "method": "degenerate"}),
    # one value: the percentile-bootstrap fallback gives a zero-width interval and no method
    Degenerate("mean_ci.interval", "one value", lambda: stats.mean_ci([0.4], bounds=(0.0, 1.0)),
               {"mean": 0.4, "lo": 0.4, "hi": 0.4, "n": 1}),
    Degenerate("checklist.coverage_interval", "8 questions, every point covered", lambda: _coverage([[1.0, 1.0]] * 8),
               (1.0, 0.6306, 1.0, "clopper_pearson")),
    Degenerate("checklist.coverage_interval", "8 questions, no point covered", lambda: _coverage([[0.0, 0.0]] * 8),
               (0.0, 0.0, 0.3694, "clopper_pearson")),
    Degenerate("checklist.coverage_interval", "8 questions, half of each covered", lambda: _coverage([[1.0, 0.0]] * 8),
               (0.5, 0.157, 0.843, "clopper_pearson")),
    Degenerate("checklist.coverage_interval", "one question", lambda: _coverage([[1.0, 0.0]]), (0.5, 0.0004, 0.9996, "clopper_pearson")),
    Degenerate("checklist.delta_interval", "8 questions, every point covered in both arms",
               lambda: _checklist_delta([[1.0]] * 8, [[1.0]] * 8), (0.0, None, None, "none")),
    Degenerate("checklist.delta_interval", "8 questions, every one from no point to both",
               lambda: _checklist_delta([[1.0, 1.0]] * 8, [[0.0, 0.0]] * 8), (1.0, 0.2704, 1.0, "tango_score")),
    Degenerate("checklist.delta_interval", "one question", lambda: _checklist_delta([[1.0]], [[0.0]]), (1.0, None, None, "none")),
    Degenerate("cross_judge.pairwise_interval", "8 questions, every one tied", lambda: _agreement(u.pairwise_scores([0] * 8)),
               (0.0, None, None, "none")),
    Degenerate("cross_judge.pairwise_interval", "5 questions, every one won", lambda: _agreement(u.pairwise_scores([1] * 5)),
               (1.0, 0.0237, 1.0, "tango_score")),
    Degenerate("cross_judge.pairwise_interval", "one question", lambda: _agreement(u.pairwise_scores([1])), (1.0, None, None, "none")),
    Degenerate("cross_judge.coverage_interval", "8 questions, every point covered in both arms",
               lambda: _agreement_coverage([[1.0]] * 8, [[1.0]] * 8), (0.0, None, None, "none")),
    Degenerate("cross_judge.coverage_interval", "8 questions, every one from no point to both",
               lambda: _agreement_coverage([[1.0, 1.0]] * 8, [[0.0, 0.0]] * 8), (1.0, 0.2704, 1.0, "tango_score")),
    # no candidate held the 0-100 scores, so mean_ci stays with its zero width at equal moves
    Degenerate("cross_judge.score_interval", "8 questions, every one 5 better", lambda: _agreement_scores(95.0, 8), (5.0, 5.0, 5.0, "degenerate")),
    Degenerate("cross_judge.score_interval", "8 questions, every one at the same score", lambda: _agreement_scores(90.0, 8),
               (0.0, 0.0, 0.0, "degenerate")),
    Degenerate("grounding.interval", "5 answers, every token in the context", lambda: _grounding([(4, 4)] * 5), (1.0, 0.4782, 1.0, "clopper_pearson")),
    Degenerate("grounding.interval", "5 answers, no token in the context", lambda: _grounding([(0, 4)] * 5), (0.0, 0.0, 0.5218, "clopper_pearson")),
    Degenerate("grounding.interval", "5 answers, every score 0.5", lambda: _grounding([(2, 4)] * 5), (0.5, 0.0944, 0.9056, "clopper_pearson")),
    Degenerate("grounding.interval", "one answer", lambda: _grounding([(4, 4)]), (1.0, 0.025, 1.0, "clopper_pearson")),
    Degenerate("novelty_sweep.interval", "5 skills, every probe new", lambda: _sweep([1.0] * 5),
               {"new_lenient": (0.4782, 1.0), "known_lenient": (0.0, 0.5218), "new_strict": (0.4782, 1.0)}),
    Degenerate("novelty_sweep.interval", "5 skills, no probe new", lambda: _sweep([0.0] * 5),
               {"new_lenient": (0.0, 0.5218), "known_lenient": (0.4782, 1.0), "new_strict": (0.0, 0.5218)}),
    Degenerate("novelty_sweep.interval", "5 skills, every share 0.5", lambda: _sweep([0.5] * 5),
               {"new_lenient": (0.0944, 0.9056), "known_lenient": (0.0944, 0.9056), "new_strict": (0.0944, 0.9056)}),
    Degenerate("novelty_sweep.interval", "one skill", lambda: _sweep([1.0]),
               {"new_lenient": (0.025, 1.0), "known_lenient": (0.0, 0.975), "new_strict": (0.025, 1.0)}),
    Degenerate("tool_preference.share_interval", "5 groups, the first-listed twin every time", lambda: _first_share(5, "first"),
               {"mean": 1.0, "ci95": [0.4782, 1.0], "n_groups": 5}),
    Degenerate("tool_preference.share_interval", "5 groups, never the first-listed twin", lambda: _first_share(5, "none"),
               {"mean": 0.0, "ci95": [0.0, 0.5218], "n_groups": 5}),
    Degenerate("tool_preference.share_interval", "5 groups, both twins every time", lambda: _first_share(5, "both"),
               {"mean": 0.5, "ci95": [0.0944, 0.9056], "n_groups": 5}),
    Degenerate("tool_preference.share_interval", "one group", lambda: _first_share(1, "first"),
               {"mean": 1.0, "ci95": [0.025, 1.0], "n_groups": 1}),
    Degenerate("tool_preference.effect_interval", "5 groups, both twins in every item", lambda: _effect(5, "both", "both"),
               {"mean": 0.0, "ci95": None, "n_groups": 5}),
    Degenerate("tool_preference.effect_interval", "5 groups, no tool until the factor", lambda: _effect(5, "none", "treated"),
               {"mean": 1.0, "ci95": [0.0237, 1.0], "n_groups": 5}),
    Degenerate("tool_preference.effect_interval", "one group", lambda: _effect(1, "none", "treated"),
               {"mean": 1.0, "ci95": None, "n_groups": 1}),
    Degenerate("clustered_ci.interval", "4 atoms", lambda: clustered_ci({f"a{i}": [1.0, 0.0] for i in range(4)}), None),
    Degenerate("clustered_ci.interval", "5 atoms x 3 probes, no success",
               lambda: clustered_ci({f"a{i}": [0.0] * 3 for i in range(5)}), [0.0, 0.7096]),
    Degenerate("clustered_ci.interval", "5 atoms x 3 probes, all successes",
               lambda: clustered_ci({f"a{i}": [1.0] * 3 for i in range(5)}), [0.2904, 1.0]),
    # every query moving alike opens both ends (#2114); significant stays the sign test of 6 or more queries
    Degenerate("sensitivity.interval", "8 queries, every rate equal", lambda: _sensitivity([1] * 8, [1] * 8), (None, None, False)),
    Degenerate("sensitivity.significant", "8 queries, every one lost", lambda: _sensitivity([1] * 8, [0] * 8), (None, None, True)),
    Degenerate("sensitivity.significant", "4 queries, every one lost", lambda: _sensitivity([1] * 4, [0] * 4), (None, None, False)),
    Degenerate("retest.floor", "6 items, identical runs", lambda: _retest([i / 10 for i in range(6)], [i / 10 for i in range(6)]), (0.0, 0)),
    Degenerate("retest.floor", "one item", lambda: _retest([0.5], [0.6]), (None, 0)),
    Degenerate("degraded_within_noise", "8 probes, every answer right", lambda: _controls(True, True, True), (0.0, None, None)),
    Degenerate("degraded_within_noise", "8 probes, lost only with the artifact", lambda: _controls(True, False, True),
               (0.0, None, False)),
    Degenerate("added_beyond_noise", "8 probes, no success in any arm", lambda: _controls(False, False, False), (0.0, None, None)),
    Degenerate("added_beyond_noise", "8 probes, gained only with the artifact", lambda: _controls(False, True, False),
               (1.0, True, None)),
    Degenerate("added_beyond_noise", "8 probes, gained only in the repeat", lambda: _controls(False, False, True),
               (-1.0, False, None)),
    Degenerate("sprt.errors", "no outcome", lambda: sprt([], 0.8), ("continue", 0)),
    Degenerate("sprt.errors", "20 misses at gate 0.8", lambda: sprt([0.0] * 20, 0.8)[0], "FAIL"),
    Degenerate("repo_security.failed", "no finding in either arm", lambda: _security(False, False), []),
    Degenerate("repo_security.failed", "every class in every cell of both arms", lambda: _security(True, True), []),
    Degenerate("repo_security.failed", "every class in every cell of the arm only", lambda: _security(False, True), _EVERY_CLASS),
)
