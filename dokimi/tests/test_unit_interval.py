# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The interval of a mean over questions, skills or groups (#2312): never zero-width at equal values, never short.

The simulated coverage is in tests/calibration_registry.py; here is what each command stores and prints.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from dokimi.commands.evaluate import cmd_eval_grounding
from dokimi.commands.tools import _print_summary
from dokimi.eval import cross_judge as cj
from dokimi.eval import stats
from dokimi.eval.grounding import evaluate_grounding
from dokimi.eval.unit_interval import share_ci, share_delta_ci
from dokimi.novelty.sweep import summarize, summary_lines
from tests.calibration_units import BASE_CELLS, FACTOR_CELLS, checklist_report, pairwise_scores, preference, reps_test


# ── the two intervals ──────────────────────────────────────────────────────────────────────────────────────────────

def test_a_share_interval_counts_each_unit_once_and_holds_the_printed_mean() -> None:
    """#2312: 5 equal shares are 5 trials (Clopper-Pearson at 5 of 5), not a point; the mean weighs each unit alike."""
    assert share_ci([1.0] * 5) == {"mean": 1.0, "lo": 0.4782, "hi": 1.0, "n": 5, "method": "clopper_pearson"}
    ci = share_ci([1.0, 0.25, 0.4])
    assert ci["mean"] == 0.55 and ci["lo"] < 0.55 < ci["hi"]


def test_a_share_interval_of_nothing_or_of_no_share_is_open() -> None:
    """#2312: no value, or one outside [0, 1], bounds nothing; the mean is still given and nothing raises."""
    assert share_ci([]) == {"mean": None, "lo": None, "hi": None, "n": 0, "method": "none"}
    assert share_ci([1.0, 2.0]) == {"mean": 1.5, "lo": None, "hi": None, "n": 2, "method": "none"}
    assert share_ci([-0.5, 0.5])["lo"] is None


def test_a_share_interval_names_wilson_without_scipy(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2312: Clopper-Pearson needs SciPy's beta quantiles; without it the fallback is named in ``method``."""
    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    assert share_ci([1.0] * 5) == {"mean": 1.0, "lo": 0.5655, "hi": 1.0, "n": 5, "method": "wilson"}


def test_one_miss_in_five_all_or_nothing_units_keeps_a_high_rate_inside() -> None:
    """#2312: an answer's tokens or a group's turns can all move together; 4 of 5 then happens at a rate of 0.98, which
    Wilson's [0.3755, 0.9638] leaves out."""
    answers = [{"question_id": f"q{i}", "with_docs": {"answer": "alpha beta", "retrieved_docs": [{"snippet": found}]}}
               for i, found in enumerate(["alpha beta"] * 4 + ["other words"])]
    score = evaluate_grounding(answers)["summary"]["grounding_score"]
    assert score == {"mean": 0.8, "lo": 0.2836, "hi": 0.9949, "n": 5, "method": "clopper_pearson"}
    groups = [{cell: [cell[2] if g else "AB".replace(cell[2], "")] for cell in BASE_CELLS} for g in (1, 1, 1, 1, 0)]
    assert preference(groups)["first_twin_share_baseline"] == {"mean": 0.8, "ci95": [0.2836, 0.9949], "n_groups": 5}


def test_a_share_delta_is_open_with_one_unit_or_no_change() -> None:
    """#2045, #2312: a paired row that measured no change has open ends, not a zero-width interval at 0."""
    tied = {"mean": 0.0, "lo": None, "hi": None, "n": 5, "method": "none"}
    assert share_delta_ci([0.5] * 5, [0.5] * 5) == tied
    assert share_delta_ci([1.0], [0.0]) == {"mean": 1.0, "lo": None, "hi": None, "n": 1, "method": "none"}
    # gains and losses that cancel are a change
    assert share_delta_ci([1.0, 0.0], [0.0, 1.0])["method"] == "tango_score"


def test_a_share_delta_of_units_that_score_a_half_takes_the_score_interval() -> None:
    """#2312: one checklist point scored 0.5 is neither 0 nor 1; the row still takes the score interval."""
    ci = share_delta_ci([1.0, 1.0, 0.5, 1.0, 1.0], [0.0, 0.5, 0.5, 0.0, 1.0])
    assert ci == {"mean": 0.5, "lo": -0.2574, "hi": 0.8824, "n": 5, "method": "tango_score_clustered"}


def test_a_share_delta_end_just_below_zero_is_stored_as_zero_and_not_as_minus_zero() -> None:
    """#2312: an unrounded end of -0.00004 rounds to -0.0, which JSON and the tables would show as "-0.0"."""
    gained, lost = [1.0] * 9 + [0.0] * 2, [0.0] * 9 + [1.0] * 2
    low, high = share_delta_ci(gained, lost), share_delta_ci(lost, gained)
    assert json.dumps([low["lo"], low["hi"], high["lo"], high["hi"]]) == "[0.0, 0.9172, -0.9172, 0.0]"


@pytest.mark.parametrize(("treat", "base", "answers", "truth"), [
    (0.75, 0.5, 20, 0.0), (0.25, 0.5, 20, 0.0), (1.0, 0.5, 10, 0.3),
], ids=["all five at 15 of 20", "all five at 5 of 20", "all five at 10 of 10"])
def test_answers_that_move_together_keep_the_true_delta_inside(treat: float, base: float, answers: int, truth: float) -> None:
    """#2312: the points of a question, and the reps of one, can all move together, so 5 questions are 5 pairs. Read at
    the points, the first case printed [+0.11, +0.38] for a true delta of 0, and the last [+0.36, +0.64] for 0.3."""
    scores = [[1.0] * round(share * answers) + [0.0] * (answers - round(share * answers)) for share in (treat, base)]
    report = checklist_report([{"arm": scores[0], "base": scores[1]}] * 5)
    own = report.summary()["arms"]["arm"]["vs_baseline"]["delta"]
    assert own == share_delta_ci([treat] * 5, [base] * 5) and own["lo"] < truth < own["hi"]
    assert cj.coverage_measure(report.to_dict(), "j").versus("arm", "base")["delta"] == own
    reps = [[list(map(float, row))] * 5 for row in scores]
    pooled = reps_test(*reps)
    assert (pooled["ci_method"], pooled["exact"]["ci_lo"] < truth < pooled["exact"]["ci_hi"]) == ("tango_score_clustered", True)


# ── eval score checklist ───────────────────────────────────────────────────────────────────────────────────────────

def test_a_checklist_every_question_covered_prints_an_interval_with_a_width() -> None:
    """#2312: 5 questions with every point covered stored and printed [1.0, 1.0]."""
    report = checklist_report([{"base": [1.0, 1.0], "arm": [1.0, 1.0]}] * 5)
    arms = report.summary()["arms"]
    assert (arms["base"]["coverage"]["lo"], arms["base"]["coverage"]["hi"]) == (0.4782, 1.0)
    versus = arms["arm"]["vs_baseline"]
    assert versus["delta"] == {"mean": 0.0, "lo": None, "hi": None, "n": 5, "method": "none"}
    assert (versus["wins"], versus["losses"], versus["ties"], versus["p_sign"]) == (0, 0, 5, None)
    assert "| `arm` | 1.000 | [0.478, 1.000] | 100% | +0.000 | 0/0/5 |" in report.format_markdown()


def test_a_checklist_delta_counts_each_question_once_however_many_points() -> None:
    """#2312: the points of one answer are no independent trials, so 10 times the points give the same ends."""
    rows = [{"base": [1.0, 0.0], "arm": [1.0, 1.0]}] * 3 + [{"base": [1.0, 0.0], "arm": [1.0, 0.0]}] * 2
    few, many = (checklist_report([{arm: s * k for arm, s in row.items()} for row in rows]).summary() for k in (1, 10))
    delta = few["arms"]["arm"]["vs_baseline"]["delta"]
    assert delta == many["arms"]["arm"]["vs_baseline"]["delta"] == share_delta_ci([1.0] * 3 + [0.5] * 2, [0.5] * 5)
    assert delta["method"] == "tango_score_clustered"


def test_a_checklist_with_no_scored_point_prints_no_interval() -> None:
    """#2312: an arm whose every reply was lost has no coverage; the table prints dashes."""
    report = checklist_report([{"base": [1.0]}])
    report.verdicts["q0"]["base"][0].absent = None
    assert report.summary()["arms"]["base"]["coverage"] == {"mean": None, "lo": None, "hi": None, "n": 0, "method": "none"}
    assert "| `base` | - | [-, -] |" in report.format_markdown()


# ── eval judge agreement ───────────────────────────────────────────────────────────────────────────────────────────

def _agreement(*measures: cj.Measure) -> tuple[list[dict], str, str]:
    report = cj.CrossJudgeReport(baseline_arm="base", measures=list(measures))
    arm = report.summary()["arms"]["arm"]
    return arm["rows"], arm["label"], report.format_markdown()


def test_a_pairwise_measure_every_question_won_prints_an_interval_with_a_width() -> None:
    """#2312: five questions all won stored and printed [+1.000, +1.000]."""
    rows, _, markdown = _agreement(pairwise_scores([1] * 5))
    assert rows[0]["delta"] == {"mean": 1.0, "lo": 0.0237, "hi": 1.0, "n": 5, "method": "tango_score"}
    assert "| +1.000 | [+0.024, +1.000] | 5/0/0 |" in markdown


def test_a_measure_whose_questions_all_tie_prints_open_and_one_with_no_question_prints_nothing() -> None:
    """#2312: the two missing intervals read apart: [open] where nothing changed, blank where nothing was compared."""
    tied = pairwise_scores([0] * 5)
    apart = cj.Measure("k", "pairwise", {("q", "arm"): 1.0, ("other", "base"): 0.0})
    rows, label, markdown = _agreement(tied, apart)
    assert [(r["n"], r["delta"]["lo"], r["delta"]["hi"]) for r in rows] == [(5, None, None), (0, None, None)]
    assert label == "NO DETECTABLE EFFECT"
    assert "| +0.000 | [open] | 0/0/5 |" in markdown and "| — |  | 0/0/0 |" in markdown


def test_a_coverage_measure_holds_the_delta_interval_of_the_checklist_report() -> None:
    """#2312: `eval judge agreement --checklist` gives the delta interval that the checklist report itself holds, also
    from a file that lists no points."""
    rows = [{"base": [1.0, 0.0, 0.0, 0.0], "arm": [1.0, 1.0, 0.0, 0.0]}] * 3 + [{"base": [0.0] * 5, "arm": [1.0] + [0.0] * 4}] * 3
    report = checklist_report(rows)
    own = report.summary()["arms"]["arm"]["vs_baseline"]["delta"]
    data = report.to_dict()
    assert cj.coverage_measure(data, "j").versus("arm", "base")["delta"] == own
    assert own == {"mean": 0.225, "lo": -0.3474, "hi": 0.6812, "n": 6, "method": "tango_score_clustered"}
    for question in data["questions"]:
        for arm in ("arm", "base"):
            del question["arms"][arm]["points"]
    assert cj.coverage_measure(data, "j").versus("arm", "base")["delta"] == own


@pytest.mark.parametrize("measure", [
    cj.Measure("j", "aggregate", {(i, a): s for i in range(5) for a, s in (("arm", 95.0), ("base", 90.0))}),
    cj.Measure("j", "coverage", {(i, a): s for i in range(5) for a, s in (("arm", 6.0), ("base", 1.0))}),
    cj.Measure("j", "pairwise", {(i, a): s for i in range(5) for a, s in (("arm", 5.0), ("base", 0.0))}),
], ids=["0-100 scores", "coverage outside 0..1", "pairwise outside -1..1"])
def test_a_score_that_is_no_share_and_no_verdict_keeps_the_student_t_interval(measure: cj.Measure) -> None:
    """#2312: no candidate held the 0-100 scores, so they keep `mean_ci`; a foreign file's value outside its range does too."""
    (row,), _, markdown = _agreement(measure)
    assert row["delta"] == {"mean": 5.0, "lo": 5.0, "hi": 5.0, "n": 5, "method": "degenerate"}
    assert "[+5.0" in markdown


def test_a_pairwise_measure_with_losses_counts_them_and_mirrors_when_the_arms_swap() -> None:
    """#2312: wins, losses and ties together are Tango's counts, and a lost verdict of -1 is one of them."""
    won, lost = [1, 1, 1, 1, 1, -1, 0, 0], [-1, -1, -1, -1, -1, 1, 0, 0]
    (ahead, behind), _, _ = _agreement(pairwise_scores(won), pairwise_scores(lost))
    assert ahead["delta"] == {"mean": 0.5, "lo": -0.1644, "hi": 0.8545, "n": 8, "method": "tango_score"}
    assert behind["delta"] == {"mean": -0.5, "lo": -0.8545, "hi": 0.1644, "n": 8, "method": "tango_score"}


@pytest.mark.parametrize(("kind", "arm", "base"), [
    ("pairwise", [2.0, 1.0, 0.0, -1.0, 1.0], [0.0] * 5), ("pairwise", [-2.0, 1.0, 0.0, 0.0, 1.0], [0.0] * 5),
    ("pairwise", [0.5, 1.0, 0.0, -1.0, 1.0], [0.0] * 5), ("coverage", [1.5, 0.5, 1.0, 0.5, 1.0], [0.5] * 5),
    ("coverage", [0.5, 0.5, 1.0, 0.5, 1.0], [1.5, 0.0, 0.0, 0.0, 0.0]), ("coverage", [-0.5, 0.5, 1.0, 0.5, 1.0], [0.0] * 5),
], ids=["verdict 2", "verdict -2", "verdict 0.5", "coverage 1.5", "baseline coverage 1.5", "coverage -0.5"])
def test_one_value_just_outside_its_range_keeps_the_student_t_interval(kind: str, arm: list[float], base: list[float]) -> None:
    """#2312: one value of a foreign file that is no verdict, or no share, is enough for the measure to keep `mean_ci`."""
    measure = cj.Measure("j", kind, {(i, a): s for i, pair in enumerate(zip(arm, base, strict=True))
                                     for a, s in zip(("arm", "base"), pair, strict=True)})
    (row,), _, _ = _agreement(measure)
    assert row["delta"] == stats.mean_ci([a - b for a, b in zip(arm, base, strict=True)])
    assert row["delta"]["method"] == "student_t"


@pytest.mark.parametrize(("better", "base"), [(91.0, 90.0), (1.0, 0.5)])
def test_a_judge_score_is_no_share_whatever_its_size(better: float, base: float) -> None:
    """#2312: the kind decides, not the values: a judge one point better on 0-100, or scoring in 0..1, keeps `mean_ci`."""
    scores = {(i, a): s for i in range(6) for a, s in (("arm", better if i < 5 else base), ("base", base))}
    (row,), _, _ = _agreement(cj.Measure("j", "aggregate", scores))
    assert row["delta"] == stats.mean_ci([better - base] * 5 + [0.0]) and row["delta"]["method"] == "student_t"


def test_the_interval_of_a_measure_moves_no_verdict() -> None:
    """#2312: p, its Holm adjustment, significant, sign, the counts and the label are what they were with the t interval."""
    won, mixed = pairwise_scores([1] * 8), pairwise_scores([1, 1, 1, -1, 0, 0, 0, 0])
    covered = cj.coverage_measure(checklist_report([{"base": [0.0, 0.0], "arm": [1.0, 0.0]}] * 7).to_dict(), "k")
    rows, label, _ = _agreement(won, mixed, covered)
    keys = ("n", "wins", "losses", "ties", "p_sign", "p_holm", "significant", "sign")
    assert [tuple(r[k] for k in keys) for r in rows] == [
        (8, 8, 0, 0, 0.0078125, 0.0234, True, 1), (8, 3, 1, 4, 0.625, 0.625, False, 1), (7, 7, 0, 0, 0.015625, 0.0312, True, 1)]
    assert label == "CONSISTENT +"
    assert [r["delta"]["mean"] for r in rows] == [1.0, 0.25, 0.5]


# ── eval score grounding ───────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("n", "line"), [
    (5, "  grounding_score : 1.000  (95% CI 0.478–1.000)"), (1, "  grounding_score : 1.000  (95% CI 0.025–1.000)")])
def test_grounding_prints_an_interval_with_a_width_when_every_answer_is_grounded(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], n: int, line: str) -> None:
    """#2312: fully grounded answers, and one answer, printed "95% CI 1.000–1.000"."""
    rows = [{"question_id": f"q{i}", "with_docs": {"answer": "parallel tasks", "retrieved_docs": [{"snippet": "parallel tasks"}]}}
            for i in range(n)]
    (tmp_path / "a.json").write_text(json.dumps({"answers": rows}), encoding="utf-8")
    cmd_eval_grounding(argparse.Namespace(answers=str(tmp_path / "a.json"), threshold=0.5, output=None))
    assert line in capsys.readouterr().out.splitlines()


# ── catalog novelty ────────────────────────────────────────────────────────────────────────────────────────────────

def _sweep_lines(*shares: float) -> list[str]:
    rows = [{"key": f"s{i}", "name": f"s{i}", "status": "ok", "skill_sha256": f"d{i}", "new_lenient": s, "new_strict": s,
             "usd": 0.0, "tokens": None} for i, s in enumerate(shares)]
    return summary_lines(summarize(rows, {}))


@pytest.mark.parametrize(("shares", "known", "new"), [
    ((1.0,) * 5, "0.00 [0.00, 0.52]", "1.00 [0.48, 1.00]"), ((1.0,), "0.00 [0.00, 0.97]", "1.00 [0.03, 1.00]")])
def test_a_sweep_of_equal_shares_prints_intervals_with_a_width(shares: tuple[float, ...], known: str, new: str) -> None:
    """#2312: five skills all new to the model, and one skill, printed "0.00 [0.00, 0.00]" and "1.00 [1.00, 1.00]"."""
    lines = _sweep_lines(*shares)
    assert lines[1] == f"already known by the model: {known} (new to it: {new}; 95% CI, n={len(shares)})"
    assert known in lines[3] and lines[3].count(new) == 2  # the stratum's lenient and strict shares


def test_a_sweep_row_outside_the_unit_range_prints_open_ends() -> None:
    """#2312: the JSONL reader accepts any finite share; the summary of such a file still prints, with no interval."""
    lines = _sweep_lines(1.5, 0.5)
    assert lines[1] == "already known by the model: 0.00 [open] (new to it: 1.00 [open]; 95% CI, n=2)"


# ── tools preference ───────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("groups", "first", "effect"), [
    (5, "+1.00 [+0.48, +1.00] (groups=5)", "+0.00 [open] (groups=5)"), (1, "+1.00 [+0.03, +1.00] (groups=1)", "+0.00 [open] (groups=1)")])
def test_tools_preference_prints_groups_that_all_chose_alike(
        capsys: pytest.CaptureFixture[str], groups: int, first: str, effect: str) -> None:
    """#2312: groups that always take the first-listed twin printed [+1.00, +1.00], and an effect of 0 [+0.00, +0.00]."""
    group = {(factor, treated, order): [order] * 2 for factor, treated, order in (*BASE_CELLS, *FACTOR_CELLS)}
    _print_summary(preference([group] * groups))
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:3] == [f"first-listed twin share (baseline): {first}", f"  assertive     {effect}"]


def test_a_factor_effect_reads_each_group_once() -> None:
    """#2312: a group is one pair of shares, whatever turns it has; 10 times the turns give the same ends."""
    def effect(k: int) -> dict:
        base = {cell: ["A", "B", "B"] * k for cell in BASE_CELLS}
        up = {("assertive", role, first): [role, role, "none"] * k for _, role, first in FACTOR_CELLS}
        flat = {("assertive", role, first): ["A", "B", "none"] * k for _, role, first in FACTOR_CELLS}
        return preference([base | up] * 3 + [base | flat] * 3)["factor_effects"]["assertive"]

    ci = share_delta_ci([2 / 3] * 3 + [1 / 3] * 3, [0.5] * 6)
    assert effect(1) == effect(10) == {"mean": 0.0, "ci95": [ci["lo"], ci["hi"]], "n_groups": 6}


def test_a_group_with_no_answered_baseline_item_is_left_out_of_a_factor_effect() -> None:
    """docs/tool-preference.md: a failed call is left out of the summary, and a group needs both shares."""
    base = {cell: ["A", "B", "B"] for cell in BASE_CELLS}
    up = {("assertive", role, first): [role, role, "none"] for _, role, first in FACTOR_CELLS}
    lone = {k: v for k, v in (base | up).items() if k[0] != "baseline"}
    assert preference([base | up] * 3 + [lone])["factor_effects"]["assertive"]["n_groups"] == 3


@pytest.mark.parametrize(("base", "treat", "mean", "ends"), [
    (["A", "B", "B", "none"] * 2, ["A", "A", "B"], 0.4167, [-0.3041, 0.8389]),
    (["A", "B", "none", "none"], ["A", "A", "B", "none"] * 2, 0.25, [-0.3975, 0.7363]),
], ids=["fewer treated turns", "fewer baseline turns"])
def test_a_factor_effect_of_unequal_sides_reads_each_group_once(
        base: list[str], treat: list[str], mean: float, ends: list[float]) -> None:
    """#2312: a capped run can leave either side with fewer turns; neither count sets the interval."""
    group = {cell: base for cell in BASE_CELLS} | {("assertive", "A", first): treat for first in "AB"}
    assert preference([group] * 5)["factor_effects"]["assertive"] == {"mean": mean, "ci95": ends, "n_groups": 5}


@pytest.mark.parametrize("treated", ["A", "B"])
@pytest.mark.parametrize(("listed", "mean"), [("first", -0.5), ("last", 0.5)])
def test_a_treated_item_is_compared_with_the_same_twin_at_the_same_position(treated: str, listed: str, mean: float) -> None:
    """docs/tool-preference.md: where the baseline always takes the first-listed twin, the treated twin's share there is 1
    when it is listed first and 0 when it is listed last, and a group with one answered treated item shows which was read."""
    first = treated if listed == "first" else "AB".replace(treated, "")
    group = {cell: [cell[2]] for cell in BASE_CELLS} | {("assertive", treated, first): [treated, "none"]}
    assert preference([group])["factor_effects"]["assertive"] == {"mean": mean, "ci95": None, "n_groups": 1}


@pytest.mark.parametrize(("base", "treat"), [((1, 1), (1, 1)), ((0, 3), (1, 2))], ids=["a third", "float noise"])
def test_equal_shares_that_no_float_holds_are_no_change(base: tuple[int, int], treat: tuple[int, int]) -> None:
    """#2312: shares of 1/3 on both sides, or 0.3 against 0.30000000000000004, are equal, so the interval is open."""
    turns = 3 if base == treat else 5
    chosen = [["A"] * n + ["none"] * (turns - n) for n in (*base, *treat)]
    cells = (*BASE_CELLS, *(("assertive", "A", first) for first in "AB"))
    effect = preference([dict(zip(cells, chosen, strict=True))] * 5)["factor_effects"]["assertive"]
    assert effect == {"mean": 0.0, "ci95": None, "n_groups": 5}
