# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The interval of a sign-flip row where every pair ties, and of a pass/fail row (#2045).

Every pair tied: both ends are open at every n, not ``[0, 0]`` from 6 pairs on. A row whose every value is 0 or 1
takes Tango's score interval (``tango_score``), which covers the true delta where the inversion covered 68-88% at 8
tasks near a pass rate of 0.9; ``p`` stays the sign-flip test's. Other rows keep the inversion.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pytest

from artifact_fixtures import artifact_fixture
from dokimi.eval import stats
from dokimi.eval.paired_proportion import paired_delta_interval, pass_fail_counts
from dokimi.eval.sign_flip import EPS, sign_flip_interval
from dokimi.repos.compare import _reading_notes, compare, format_compare, sign_flip_summary
from dokimi.subjects.evidence import build_skill_evidence
from dokimi.subjects.evidence_check import comparability, protocol_digest

SCORECARD = Path(__file__).parent / "fixtures" / "artifacts" / "subject_scorecard.v2.json"


def _pairs(baseline: list[float], treatment: list[float]) -> list[dict]:
    return [{"task": f"t{i}", "baseline": b, "treatment": t, "delta": t - b}
            for i, (b, t) in enumerate(zip(baseline, treatment, strict=True))]


def _evaluations(treatment: list[float], control: list[float]) -> list[dict]:
    return [{"question_id": f"q{i}", "scores": {"baseline": {"aggregate": c}, "a": {"aggregate": t}}}
            for i, (t, c) in enumerate(zip(treatment, control, strict=True))]


def _gate_cell(batch: Path, task: str, arm: str, success: bool, turns: int = 10) -> None:
    """A finished gate cell of ``repo run``, one per task and arm, of ``turns`` agent turns."""
    rd = batch / f"{task}__{arm.replace(':', '-')}__m-1__r1"
    rd.mkdir(parents=True)
    grade = {"status": "graded", "pass": success, "success": success, "score": None, "score_only": False,
             "reasons": []}
    rec = {"task": task, "arm": arm, "model": "m-1", "rep": 1, "score_task": False, "grade": grade,
           "harness_version": "1.0", "score_max": None, "model_resolved": None,
           "agent": {"cost_usd": 0.1, "num_turns": turns, "timed_out": False, "is_error": False, "rc": None,
                     "over_budget": False, "network": "none"}}
    (rd / "meta.json").write_text("{}")
    (rd / "result.json").write_text(json.dumps(rec))
    (rd / "grade.json").write_text(json.dumps({"metrics": {}}))


def _scorecard(significance: dict) -> dict:
    """The committed scorecard fixture with one cell: a baseline and the arm ``skill:s`` of ``significance``."""
    base = json.loads(SCORECARD.read_text(encoding="utf-8"))
    base["subject"] = {"id": "s", "kind": "skill", "ref": "skills/s", "ref_digest": "sha256:" + "b" * 64,
                       "distribution_digest": "sha256:" + "a" * 64, "members": []}
    per_arm = {"baseline": {"avg_aggregate": 0.25, "delta_vs_baseline": None, "n": 8},
               "skill:s": {"avg_aggregate": 0.875, "delta_vs_baseline": 0.625, "n": 8, "significance": significance}}
    base["cells"] = [{"product": "oneTBB", "questions": "q.json", "matrix_cell": "c1", "artifact": "c1.json",
                      "model": "m", "provider": "p", "harness": "arms-runner", "baseline_arm": "baseline",
                      "plugin_set": "none", "summary": {"per_arm": per_arm}, "cost_summary": {}}]
    return artifact_fixture("subject_scorecard", base, closed=False)


@pytest.mark.parametrize("n", [6, 8, 20])
def test_every_pair_tied_has_open_ends_at_every_n(n):
    res = stats.paired_test([1.0] * n, [1.0] * n)
    assert (res["p"], res["significant"], res["ci_lo"], res["ci_hi"], res["exact"]["ci_lo"], res["exact"]["ci_hi"]) == (
        None, None, None, None, None, None)


def test_deltas_at_the_tie_width_are_ties_and_get_open_ends():
    # a delta is a tie when abs(delta) <= its width (tie_widths), EPS at values of 1, as p reads it
    assert sign_flip_interval([EPS] * 8, None, magnitudes=[1.0] * 8) == (None, None)


@pytest.mark.parametrize("n", [6, 8, 20])
def test_a_repo_compare_row_of_ties_has_open_ends_at_every_n(n):
    row = sign_flip_summary(_pairs([1.0] * n, [1.0] * n))
    assert (row["p"], row["delta"]["lo"], row["delta"]["hi"]) == (None, None, None)


@pytest.mark.parametrize("n", [6, 8, 20])
def test_a_score_row_of_ties_has_open_ends_at_every_n(n):
    scores = stats.paired_test([7.0] * n, [7.0] * n)  # not pass/fail: the inversion's own path, no measured zero
    assert (scores["ci_lo"], scores["ci_hi"], scores["ci_method"]) == (None, None, "sign_flip_inversion")


def test_a_pass_fail_row_takes_tangos_interval_and_keeps_the_sign_flip_p():
    # five tasks gained, none lost, three tied: the sign-flip p is McNemar's exact 0.0625, under the floor rule,
    # while Tango's interval excludes 0
    treatment, control = [1.0] * 6 + [0.0] * 2, [0.0] * 5 + [1.0] + [0.0] * 2
    res = stats.paired_test(treatment, control)
    assert (res["ci_lo"], res["ci_hi"], res["ci_method"], res["p"], res["significant"]) == (
        *paired_delta_interval(5, 0, 8), "tango_score", 0.0625, None) == (0.0177, 0.8976, "tango_score", 0.0625, None)
    scores = stats.arm_significance(_evaluations([50.0 + 50.0 * t for t in treatment], [50.0 + 50.0 * c for c in control]),
                                    "baseline")
    assert scores["a"]["ci_method"] == "sign_flip_inversion"  # scores 50 and 100 are not pass/fail
    arm = stats.arm_significance(_evaluations(treatment, control), "baseline")["a"]
    assert (arm["ci_lo"], arm["ci_hi"], arm["ci_method"]) == (0.0177, 0.8976, "tango_score")


def test_only_values_of_0_and_1_are_pass_fail():
    assert pass_fail_counts([1.0, 1.0, 0.0, True], [0.0, 1.0, 1.0, False]) == (2, 1)
    assert pass_fail_counts([0.0, 0.5, 1.0], [0.0, 0.0, 1.0]) is None  # a pass rate over two runs
    with pytest.raises(ValueError):  # an arm of one task more is no pairing, not a count of the shorter one
        pass_fail_counts([1.0, 0.0], [0.0])


def test_a_row_of_halves_or_of_scores_keeps_the_inversion():
    halves = stats.paired_test([0.0, 0.5, 1.0, 1.0, 1.0, 0.5, 1.0], [0.0, 0.0, 1.0, 0.0, 0.5, 0.0, 0.0])
    scores = stats.paired_test([4.0] * 6 + [3.0], [3.0] * 7)  # deltas of +1 and 0, but scores 3 and 4
    assert (halves["ci_method"], scores["ci_lo"], scores["ci_hi"], scores["ci_method"]) == (
        "sign_flip_inversion", 0.5, 1.0, "sign_flip_inversion")


def test_a_gate_interval_that_excludes_0_against_a_p_over_005_is_flagged(tmp_path):
    b = tmp_path / "b"
    for i in range(8):  # five up, three tied: p 0.0625, under the floor rule, so out of Holm's family
        _gate_cell(b, f"t{i}", "guidance:none", success=i >= 5)
        _gate_cell(b, f"t{i}", "guidance:raw", success=True)
    s = compare([b], "guidance:none")
    [gate] = [r for r in s["comparisons"] if r["measure"] == "gate"]
    assert gate["delta"] == {"mean": 0.625, "lo": 0.0177, "hi": 0.8976, "method": "tango_score"}
    assert (gate["p"], gate["p_holm"], gate["interval_p_disagree"]) == (0.0625, None, True)
    notes = [line for line in format_compare(s).splitlines() if line.startswith(("  gate:", "  gate inconclusive"))]
    assert notes == ["  gate: the interval [+0.018, +0.898] excludes 0 but p 0.0625 is ≥ 0.05: the interval is "
                     "Tango's score interval, not the sign-flip test's; p decides this row"]


def test_a_descriptive_pass_fail_row_keeps_its_flag_and_gets_no_note(tmp_path):
    b = tmp_path / "b"
    for i in range(8):  # turns of 0 and 1: five up, three tied, a descriptive row outside Holm's family
        _gate_cell(b, f"t{i}", "guidance:none", success=True, turns=0)
        _gate_cell(b, f"t{i}", "guidance:raw", success=True, turns=int(i < 5))
    s = compare([b], "guidance:none")
    [turns] = [r for r in s["comparisons"] if r["measure"] == "turns"]
    assert (turns["delta"]["method"], turns["p"], turns["interval_p_disagree"]) == ("tango_score", 0.0625, True)
    assert [line for line in format_compare(s).splitlines() if line.startswith("  turns:")] == []  # notes read gate and score


def test_evidence_of_a_pass_fail_arm_keeps_the_sign_flip_test_and_its_rule():
    sig = {"ci_confidence": 0.95, "ci_lo": 0.0177, "ci_hi": 0.8976, "ci_method": "tango_score", "correction": "holm",
           "delta_mean": 0.625, "n": 8, "family_tested": 1, "p_adjusted": 0.0625, "significant_adjusted": False}
    [skill] = [r for r in build_skill_evidence(_scorecard(sig))["results"] if r["arm"] == "skill:s"]
    # the interval stays tango_score in skill["ci"]; the test, its rule and comparability are the sign-flip test's
    assert (skill["protocol"]["resolved"]["test"], skill.get("verdict_rule", {}).get("test"),
            "verdict without verdict_rule" in skill["non_comparable"]) == ("sign_flip_inversion",) * 2 + (False,)
    # the interval's method is no disagreement with the test: the only reason left is the fixture's missing judge
    assert comparability(skill) == ["judged result without judge_model"]


def test_a_tango_interval_agrees_only_with_the_sign_flip_test():
    def reasons(test: str) -> list[str]:
        resolved = {"test": test}
        return comparability({"metric_spec": {"judged": False}, "ci": {"method": "tango_score"},
                              "protocol": {"resolved": resolved, "digest": protocol_digest(resolved)}})

    assert reasons("sign_flip_inversion") == []
    assert reasons("student_t") == ["ci.method differs from protocol.resolved.test"]


def test_a_mostly_tied_binary_row_keeps_a_tango_end_between_0_and_5e_5():
    # six gained of 100 000: p 0.03125; Tango's lower end is 1.2e-05, which 4 places would print as 0.0
    treatment, control = [1.0] * 6 + [0.0] * 99_994, [0.0] * 100_000
    res = stats.paired_test(treatment, control)
    assert (res["p"], res["ci_method"], res["ci_lo"], res["exact"]["ci_lo"] > 0) == (0.0312, "tango_score", 1.2e-05, True)
    assert paired_delta_interval(6, 0, 100_000) == (0.0, 0.0001)  # the 4-place interval of McNemar's callers
    row = sign_flip_summary(_pairs(control, treatment))
    assert (row["delta"]["lo"], row["interval_p_disagree"]) == (1.2e-05, False)
    assert _reading_notes([{**row, "measure": "gate", "p_holm": None}], 1) == []


@pytest.mark.parametrize("args", [(0, 0, 0), (-1, 0, 5), (0, -1, 5), (3, 3, 5)])
def test_a_count_outside_the_pairs_is_refused(args):
    with pytest.raises(ValueError, match="need n >= 1"):
        paired_delta_interval(*args)


def _truth(base: float, effect: float, sd: float = 1.5) -> float:
    """E[expit(z + effect) - expit(z)] over z ~ N(logit(base), sd), on a fine grid."""
    z0, step = math.log(base / (1 - base)), 0.001
    xs = [i * step for i in range(-8000, 8001)]
    w = [math.exp(-x * x / 2) for x in xs]
    total = sum(wi * (1 / (1 + math.exp(-(z0 + sd * x + effect))) - 1 / (1 + math.exp(-(z0 + sd * x))))
                for wi, x in zip(w, xs, strict=True))
    return total / sum(w)


@pytest.mark.parametrize(("base", "tasks"), [(0.9, 8), (0.9, 12), (0.5, 8)])
def test_a_pass_fail_interval_covers_95_percent(base, tasks):
    # the model of #2045: a task's pass logit is the base rate's plus N(0, 1.5), the treatment adds 1; the
    # inversion covered 88.5% (0.9, 8 tasks), 91.2% and 92.8% of these with the tied rows counted as covered
    n, z0, truth = 2000, math.log(base / (1 - base)), _truth(base, 1.0)
    covered = 0
    for seed in range(1000, 1000 + n):
        rng, t, c = random.Random(seed), [], []
        for _ in range(tasks):
            z = z0 + rng.gauss(0, 1.5)
            c.append(float(rng.random() < 1 / (1 + math.exp(-z))))
            t.append(float(rng.random() < 1 / (1 + math.exp(-(z + 1.0)))))
        res = stats.paired_test(t, c, seed=seed)
        covered += (res["ci_lo"] is None or res["ci_lo"] <= truth) and (res["ci_hi"] is None or truth <= res["ci_hi"])
    assert covered / n >= 0.95 - 2 * math.sqrt(0.95 * 0.05 / n), covered / n
