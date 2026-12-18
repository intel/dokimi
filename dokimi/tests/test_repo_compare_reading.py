# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo compare`: the start context of each arm, `--task`, and the notes that keep a row from being misread."""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

import pytest

from dokimi.repos.compare import CompareError, _inconclusive_note, _round, compare, format_compare, min_detectable, sign_flip_summary
from dokimi.repos.runner import cell_name
from repo_eval_fixture import cli_parser

from test_repo_compare import _cell, _row
from tests.cli_refusal import refusal


def _first(batch: Path, task: str, arm: str, rep: int, tokens: int | None) -> None:
    """A finished gate cell whose ``agent`` records ``first_prompt_tokens`` (left out for ``None``: an older batch)."""
    _cell(batch, task, arm, rep)
    path = batch / f"{task}__{arm.replace(':', '-')}__m-1__r{rep}" / "result.json"
    rec = json.loads(path.read_text())
    if tokens is not None:
        rec["agent"]["first_prompt_tokens"] = tokens
    path.write_text(json.dumps(rec))


def test_first_prompt_tokens_is_compared_per_task_over_the_cells_that_have_it(tmp_path):
    b = tmp_path / "b"
    for task, base, treat in (("t1", (16_310, 16_320), (19_370, 19_390)), ("t2", (16_300, None), (19_400, 19_380))):
        for rep, (x, y) in enumerate(zip(base, treat, strict=True), 1):
            _first(b, task, "guidance:none", rep, x)
            _first(b, task, "guidance:raw", rep, y)
    row = _row(compare([b], "guidance:none"), "first_prompt_tokens")
    by_task = {t["task"]: t for t in row["tasks"]}
    assert by_task["t1"]["baseline"] == 16_315 and by_task["t1"]["treatment"] == 19_380
    assert by_task["t2"]["baseline"] == 16_300 and by_task["t2"]["n_baseline"] == 1  # the cell without it is left out
    assert row["delta"]["mean"] == pytest.approx((3_065 + 3_090) / 2) and row["p_holm"] is None


def test_first_prompt_tokens_of_an_older_batch_is_no_row_not_zero(tmp_path):
    old, mixed, reverse = tmp_path / "old", tmp_path / "mixed", tmp_path / "reverse"
    for rep in (1, 2):
        _first(old, "t1", "guidance:none", rep, None)
        _first(old, "t1", "guidance:raw", rep, None)
        _first(mixed, "t1", "guidance:none", rep, None)
        _first(mixed, "t1", "guidance:raw", rep, 19_380)
        _first(reverse, "t1", "guidance:none", rep, 16_315)
        _first(reverse, "t1", "guidance:raw", rep, None)
    s = compare([old], "guidance:none")
    assert "first_prompt_tokens" not in {r["measure"] for r in s["comparisons"]}
    assert not s["unpaired"] and not s["warnings"]
    for batch in (mixed, reverse):  # the arm without it is the baseline, then the treatment
        s = compare([batch], "guidance:none")
        assert "first_prompt_tokens" not in {r["measure"] for r in s["comparisons"]} and not s["unpaired"]
        assert s["warnings"] == ["guidance:raw m-1: only one arm reports first_prompt_tokens for any shared task; "
                                 "not compared"]


def _three_tasks(b: Path) -> None:
    for task, base_ok in (("t1", False), ("t2", True), ("t3", False)):
        _cell(b, task, "guidance:none", 1, success=base_ok)
        _cell(b, task, "guidance:raw", 1)
    _cell(b, "t4", "guidance:none", 1)  # only one arm ran it: unpaired, unless --task leaves it out
    (b / "t4__guidance-raw__m-1__r1").mkdir()
    (b / "t4__guidance-raw__m-1__r1" / "meta.json").write_text("{}")  # started, never finished: missing


def test_task_compares_only_the_named_tasks_and_says_so(tmp_path):
    b = tmp_path / "b"
    _three_tasks(b)
    whole = compare([b], "guidance:none")
    assert whole["task_filter"] is None and _row(whole, "gate")["n_tasks"] == 3
    assert [u["task"] for u in whole["unpaired"]] == ["t4"] and len(whole["missing"]) == 1
    s = compare([b], "guidance:none", tasks=["t1", "t2"])
    gate = _row(s, "gate")
    assert [t["task"] for t in gate["tasks"]] == ["t1", "t2"] and gate["up"] == 1
    assert s["unpaired"] == [] and s["missing"] == [] and s["cells"] == 4
    assert s["task_filter"] == {"tasks": ["t1", "t2"], "of": 4, "dropped_arms": []}
    assert "  tasks: 2 of 4 (--task)" in format_compare(s).splitlines()
    assert "(--task)" not in format_compare(whole)


def test_cli_task_is_repeatable_and_lands_in_the_json(tmp_path, capsys):
    b = tmp_path / "b"
    _three_tasks(b)
    args = cli_parser().parse_args(["repo", "compare", str(b), "--baseline", "guidance:none",
                                      "--task", "t3", "--task", "t4", "--json"])
    args.func(args)
    out = json.loads(capsys.readouterr().out)["data"]
    assert out["task_filter"] == {"tasks": ["t3", "t4"], "of": 4, "dropped_arms": []}
    assert [t["task"] for t in _row(out, "gate")["tasks"]] == ["t3"]
    assert [u["task"] for u in out["unpaired"]] == ["t4"] and len(out["missing"]) == 1


def test_task_matches_a_missing_cell_by_its_task_not_by_a_prefix(tmp_path):
    # a task id may contain "__": the unfinished cell of fix__a is not a cell of fix
    b = tmp_path / "b"
    for task in ("fix", "fix__a"):
        _cell(b, task, "guidance:none", 1)
        _cell(b, task, "guidance:raw", 1)
    (b / "fix__a__guidance-raw__m-1__r2").mkdir()
    (b / "fix__a__guidance-raw__m-1__r2" / "meta.json").write_text("{}")  # started, never finished: missing
    s = compare([b], "guidance:none", tasks=["fix"])
    assert s["missing"] == [] and s["task_filter"] == {"tasks": ["fix"], "of": 2, "dropped_arms": []}
    assert "  tasks: 1 of 2 (--task)" in format_compare(s).splitlines()
    assert "cells missing" not in format_compare(s)
    assert compare([b], "guidance:none", tasks=["fix__a"])["missing"] == ["b/fix__a__guidance-raw__m-1__r2"]


def test_task_reads_a_missing_cell_s_task_from_its_meta_or_the_known_ids(tmp_path):
    # cell names keep a "__" of the task, the arm and the model: fix__guidance-raw__m__v1__r2 is a cell of fix,
    # though a task fix__guidance-raw exists too
    b, model = tmp_path / "b", "m__v1"
    for task in ("fix", "fix__a", "fix__guidance-raw"):
        _cell(b, task, "guidance:none", 1, model=model)
        _cell(b, task, "skill:lint__v2", 1, model=model)
    started = {cell_name("fix", "guidance:raw", model, 2): "fix",
               cell_name("fix__a", "skill:lint__v2", model, 2): "fix__a"}
    for cell, task in started.items():
        (b / cell).mkdir()
        (b / cell / "meta.json").write_text(json.dumps({"task": task}))  # what repo run writes at the start
    planned = [cell_name("fix", "skill:lint__v2", model, 3), cell_name("fix__a", "guidance:none", model, 3),
               cell_name("gone", "guidance:none", model, 1)]
    (b / "_eval").mkdir()
    (b / "_eval" / "plan.json").write_text(json.dumps({"cells": [p.parent.name for p in b.glob("*/result.json")]
                                                       + [*started, *planned]}))
    fix = compare([b], "guidance:none", tasks=["fix"])
    assert fix["missing"] == ["b/fix__guidance-raw__m__v1__r2", "b/fix__skill-lint__v2__m__v1__r3"]
    assert compare([b], "guidance:none", tasks=["fix__a"])["missing"] == ["b/fix__a__guidance-none__m__v1__r3",
                                                                         "b/fix__a__skill-lint__v2__m__v1__r2"]
    assert compare([b], "guidance:none", tasks=["fix__guidance-raw"])["missing"] == []
    # a planned cell of a task no finished cell has belongs to no selection, but is missing without one
    assert "b/gone__guidance-none__m__v1__r1" in compare([b], "guidance:none")["missing"]


def test_an_arm_or_metric_error_under_task_says_the_selection_is_the_reason(tmp_path):
    b = tmp_path / "b"
    _cell(b, "t1", "guidance:none", 1)
    _cell(b, "t1", "guidance:raw", 1)
    for arm in ("guidance:none", "guidance:other"):  # guidance:other ran only t2, with the metric
        _cell(b, "t2", arm, 1, metrics={"tok": 3.0})
    with pytest.raises(CompareError, match=r"no finished cell matches the treatment 'guidance:other' among the "
                                           r"--task selection$"):
        compare([b], "guidance:none", treatments=["guidance:other"], tasks=["t1"])
    with pytest.raises(CompareError, match=r"no finished cell matches the baseline 'guidance:other' among the "
                                           r"--task selection$"):
        compare([b], "guidance:other", tasks=["t1"])
    with pytest.raises(CompareError, match=r"reports a numeric or boolean --metric tok among the --task selection$"):
        compare([b], "guidance:none", metrics=("tok",), tasks=["t1"])
    with pytest.raises(CompareError, match=r"^no finished cell matches the treatment 'guidance:nope'$"):
        compare([b], "guidance:none", treatments=["guidance:nope"])  # without --task, no selection to name


def test_task_names_an_arm_that_ran_none_of_the_selected_tasks(tmp_path):
    b = tmp_path / "b"
    for task in ("t1", "t2", "t3"):
        _cell(b, task, "guidance:none", 1)
        _cell(b, task, "guidance:other", 1)
    for task in ("t1", "t2"):  # guidance:raw ran only t1 and t2
        _cell(b, task, "guidance:raw", 1)
    s = compare([b], "guidance:none", tasks=["t3"])
    assert s["treatments"] == ["guidance:other"] and s["task_filter"]["dropped_arms"] == ["guidance:raw"]
    assert ("  not compared, no finished cell among the --task selection: guidance:raw"
            in format_compare(s).splitlines())
    named = compare([b], "guidance:none", treatments=["guidance:other"], tasks=["t3"])  # --arm: nothing drops out
    assert named["task_filter"]["dropped_arms"] == [] and "not compared" not in format_compare(named)
    assert compare([b], "guidance:none", tasks=["t1"])["task_filter"]["dropped_arms"] == []


def test_task_refuses_an_id_no_cell_has(tmp_path, capsys):
    b = tmp_path / "b"
    _three_tasks(b)
    with pytest.raises(CompareError, match=r"has --task t9, fix_x$"):
        compare([b], "guidance:none", tasks=["t1", "t9", "fix_x"])
    args = cli_parser().parse_args(["repo", "compare", str(b), "--baseline", "guidance:none", "--task", "t9"])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2 and "no finished cell of the compared batches has --task t9" in capsys.readouterr().err


def test_min_detectable_effect_arithmetic():
    # The recall row that read as "no gain": SD 0.222 of the per-task deltas over 26 tasks, t quantiles at df 25
    assert min_detectable(0.222, 26) == pytest.approx(0.126946, abs=1e-6)
    # half the spread or 4x the tasks: about the same figure, the t quantiles shrink a little with the tasks
    assert min_detectable(0.222, 26) == pytest.approx(min_detectable(0.444, 104), rel=0.05)


def test_min_detectable_uses_t_quantiles_at_small_n():
    # four tasks: the planning figure takes t at df 3 (t(0.975, 3) = 3.182, t(0.80, 3) = 0.978), not normal ones
    assert min_detectable(0.456435, 4) == pytest.approx(0.949594, abs=1e-6)


def _score_tasks(b: Path, deltas: list[float], base: float) -> None:
    for i, d in enumerate(deltas):
        _cell(b, f"review_{i}", "guidance:none", 1, score=base)
        _cell(b, f"review_{i}", "guidance:raw", 1, score=base + d)


MDE_NOTE = ("  score inconclusive: the interval includes 0; an uncorrected t-test estimate puts the effect 80% power "
            "detects at this spread at about ±{:.3f} ({} tasks), before Holm and not for the sign-flip test")


def test_an_interval_across_zero_is_inconclusive_with_its_mde(tmp_path):
    # six changed tasks: the sign-flip p can go down to 2/64, so 80% power names an effect
    _score_tasks(tmp_path / "b", [0.5, -0.5, 0.25, -0.25, 0.5, -0.5], 0.5)  # sample SD 0.474342
    s = compare([tmp_path / "b"], "guidance:none")
    score = _row(s, "score")
    assert score["mde"] == pytest.approx(min_detectable(0.474342, 6), abs=1e-6) and score["mde"] > 0.6
    assert score["interval_p_disagree"] is False
    text = format_compare(s)
    assert MDE_NOTE.format(score["mde"], 6) in text.splitlines()
    assert "no effect" not in text
    _score_tasks(tmp_path / "one", [0.5], 0.5)
    one = compare([tmp_path / "one"], "guidance:none")
    assert _row(one, "score")["mde"] is None and "inconclusive" not in format_compare(one)


@pytest.mark.parametrize("deltas,changed,floor,ends", [
    ([0.5, -0.5, 0.25, -0.25], 4, "0.125", (None, None)),  # four tasks, SD 0.456435: a t power figure says ±0.950
    ([0.5, -0.5, 0.25, -0.25, 0.5, 0.0], 5, "0.0625", (-0.5, 0.5)),  # six tasks, one tied: five changed
])
def test_no_mde_where_the_sign_flip_p_cannot_reach_005(tmp_path, deltas, changed, floor, ends):
    _score_tasks(tmp_path / "b", deltas, 0.5)
    s = compare([tmp_path / "b"], "guidance:none")
    score = _row(s, "score")
    assert score["mde"] is None and (score["delta"]["lo"], score["delta"]["hi"]) == ends
    assert (f"  score inconclusive: the interval includes 0; with {changed} changed tasks the sign-flip p cannot "
            f"go below {floor}: no effect can reach p < 0.05 here") in format_compare(s).splitlines()
    assert "80% power" not in format_compare(s)


SIX_MIXED = [0.5, -0.5, 0.25, -0.25, 0.5, -0.5]  # six changed tasks: a sign-flip p floor of 2/64
HOLM_NOTE = ("  score inconclusive: the interval includes 0; with Holm over 2 rows that can reach p < 0.05, p_holm "
             "cannot go below {} here: no effect can reach p_holm < 0.05")


def _two_score_arms(b: Path, raw: list[float], other: list[float]) -> None:
    for i, (r, o) in enumerate(zip(raw, other, strict=True)):
        _cell(b, f"review_{i}", "guidance:none", 1, score=0.5)
        _cell(b, f"review_{i}", "guidance:raw", 1, score=0.5 + r)
        _cell(b, f"review_{i}", "guidance:other", 1, score=0.5 + o)


def test_no_mde_where_holm_over_the_family_keeps_p_holm_from_005(tmp_path):
    # each row alone could reach p 2/64; Holm over two rows doubles the smaller, so p_holm cannot go below 0.0625
    _two_score_arms(tmp_path / "b", SIX_MIXED, SIX_MIXED)
    s = compare([tmp_path / "b"], "guidance:none")
    for arm in ("guidance:raw", "guidance:other"):
        score = _row(s, "score", treatment=arm)
        assert score["mde"] is None and score["p_holm_floor"] == 0.0625
        assert score["delta"]["lo"] < 0 < score["delta"]["hi"]
    text = format_compare(s)
    assert text.splitlines().count(HOLM_NOTE.format("0.0625")) == 2 and "80% power" not in text


def test_a_row_holm_still_lets_reach_005_keeps_its_mde(tmp_path):
    # eight changed tasks: a floor of 2/256, which Holm over two rows takes to 0.0156; six: 2/64 to 0.0625
    eight = [0.5, -0.5, 0.25, -0.25, 0.5, -0.5, 0.25, -0.25]
    _two_score_arms(tmp_path / "b", eight, [*SIX_MIXED, 0.0, 0.0])
    s = compare([tmp_path / "b"], "guidance:none")
    raw, other = _row(s, "score"), _row(s, "score", treatment="guidance:other")
    assert raw["p_holm_floor"] == 0.0156 and raw["delta"]["lo"] < 0 < raw["delta"]["hi"]
    assert raw["mde"] == pytest.approx(min_detectable(statistics.stdev(eight), 8), abs=1e-6)
    assert other["p_holm_floor"] == 0.0625 and other["mde"] is None
    lines = format_compare(s).splitlines()
    # the figure is the one-row t estimate: Holm (raw p < 0.025 here) only decides that it is given
    assert MDE_NOTE.format(raw["mde"], 8) in lines
    assert HOLM_NOTE.format("0.0625") in lines


def test_a_gate_row_of_two_changed_tasks_has_no_mde(tmp_path):
    b = tmp_path / "b"
    for task, base_ok in (("t1", False), ("t2", False), ("t3", True)):  # gate deltas [1, 1, 0]
        _cell(b, task, "guidance:none", 1, success=base_ok)
        _cell(b, task, "guidance:raw", 1)
    s = compare([b], "guidance:none")
    gate = _row(s, "gate")
    # 0/1 values: Tango's interval, bounded at 3 tasks, where the inversion's ends were open (#2045)
    assert gate["p"] == 0.5 and (gate["delta"]["lo"], gate["delta"]["hi"]) == (-0.404, 0.9823) and gate["mde"] is None
    assert ("  gate inconclusive: the interval includes 0; with 2 changed tasks the sign-flip p cannot go below "
            "0.5: no effect can reach p < 0.05 here") in format_compare(s).splitlines()


def test_the_issue_score_row_now_includes_zero_as_its_p_says(tmp_path):
    # the 6-task score row of #292: a percentile bootstrap gave [+0.028, +0.250] against p 0.25
    _score_tasks(tmp_path / "b", [0.0, 0.0, 0.333, 0.167, 0.0, 0.333], 0.0)
    s = compare([tmp_path / "b"], "guidance:none")
    score = _row(s, "score")
    assert score["p"] == 0.25 and score["interval_p_disagree"] is False  # three changed deltas: p cannot go lower
    # bounded at six tasks: a shift below 0 puts all six on one side (p 2/64), so 0 itself is the lower end
    assert (score["delta"]["mean"], score["delta"]["lo"], score["delta"]["hi"]) == (0.1388, 0.0, 0.333)
    lines = format_compare(s).splitlines()
    assert ("  score inconclusive: the interval includes 0; with 3 changed tasks the sign-flip p cannot go below "
            "0.25: no effect can reach p < 0.05 here") in lines
    assert not any(line.startswith("  score: the interval") for line in lines)


def _six_of_seven_up(b: Path, treatments: tuple[str, ...]) -> None:
    """Gate deltas six +1 and one tie for each treatment: sign-flip p 2/64 for each."""
    for i in range(7):
        _cell(b, f"t{i}", "guidance:none", 1, success=i == 6)
        for arm in treatments:
            _cell(b, f"t{i}", arm, 1)


def test_a_gate_interval_against_p_holm_is_flagged(tmp_path):
    # two treatments: p 0.031 each, Holm 0.0625; the interval excludes 0, so the two disagree
    _six_of_seven_up(tmp_path / "b", ("guidance:raw", "guidance:other"))
    s = compare([tmp_path / "b"], "guidance:none")
    for arm in ("guidance:raw", "guidance:other"):
        gate = _row(s, "gate", treatment=arm)
        assert gate["delta"]["lo"] > 0 and gate["p"] == pytest.approx(2 / 64) and gate["p_holm"] == 0.0625
        assert gate["interval_p_disagree"] is True
    notes = [line for line in format_compare(s).splitlines() if line.startswith("  gate: the interval")]
    assert notes == ["  gate: the interval [+0.111, +0.993] excludes 0 but p_holm 0.0625 is ≥ 0.05: the interval is "
                     "Tango's score interval, not the sign-flip test's; p_holm decides this row"] * 2  # 0/1 values (#2045)


def test_a_small_interval_against_p_holm_prints_its_ends_off_zero(tmp_path):
    # six score deltas of +0.0002 per treatment: both ends +0.0002, which 3 decimals would print as +0.000
    b = tmp_path / "b"
    for i in range(6):
        _cell(b, f"t{i}", "guidance:none", 1, score=0.5)
        for arm in ("guidance:raw", "guidance:other"):
            _cell(b, f"t{i}", arm, 1, score=0.5002)
    s = compare([b], "guidance:none")
    assert _row(s, "score")["delta"]["lo"] > 0 and _row(s, "score")["p_holm"] == 0.0625
    lines = format_compare(s).splitlines()
    assert [line.split()[4:7] for line in lines if line.startswith("  score  ")] == [
        ["+0.0002", "[+0.0002,", "+0.0002]"]] * 2  # the mean keeps 2 significant digits too (#1258)
    assert [line for line in lines if line.startswith("  score: the interval")] == [
        "  score: the interval [+0.0002, +0.0002] excludes 0 but p_holm 0.0625 is ≥ 0.05: the interval is "
        "uncorrected; p_holm decides this row"] * 2


def test_a_family_of_one_has_nothing_to_disagree_with(tmp_path):
    # p_holm is the raw p 0.031 there, and the interval agrees with the raw p: no note
    _six_of_seven_up(tmp_path / "one", ("guidance:raw",))
    one = compare([tmp_path / "one"], "guidance:none")
    gate = _row(one, "gate")
    assert gate["p_holm"] == 0.0312 and gate["delta"]["lo"] > 0 and gate["interval_p_disagree"] is False
    assert "gate: the interval" not in format_compare(one)


def test_a_descriptive_p_below_005_is_named_as_uncorrected(tmp_path):
    b = tmp_path / "b"
    for i, turns in enumerate([11, 11, 11, 11, 11, 30]):  # every task up, one far up: sign-flip p 2/64
        _cell(b, f"fix_{i}", "guidance:none", 1, turns=10)
        _cell(b, f"fix_{i}", "guidance:raw", 1, turns=turns)
    s = compare([b], "guidance:none")
    turns = _row(s, "turns")
    # the interval excludes 0 as p does (a t interval included it): a descriptive row cannot disagree now
    assert turns["p"] == pytest.approx(2 / 64) and (turns["delta"]["lo"], turns["delta"]["hi"]) == (1.0, 20.0)
    assert turns["interval_p_disagree"] is False and _row(s, "gate")["interval_p_disagree"] is False
    lines = format_compare(s).splitlines()
    assert not any(line.startswith("  turns: the interval") for line in lines)
    assert ("  p < 0.05 on turns: descriptive rows, their p uncorrected and outside Holm's family, which covers "
            "gate and score only") in lines


def _pairs_at(base: float, deltas: list[float]) -> list[dict]:
    return [{"task": f"t{i}", "baseline": base, "treatment": base + d, "delta": d} for i, d in enumerate(deltas)]


def test_per_task_values_and_arm_means_below_5e7_keep_two_significant_digits():
    row = sign_flip_summary(_pairs_at(1e-12, [1e-12, 2e-12, 3e-12, 4e-12, 5e-12, 6e-12, 2.5e-12, 3.5e-12]))  # #1224
    assert row["tasks"][0] == {"task": "t0", "baseline": 1e-12, "treatment": 2e-12, "delta": 1e-12}
    assert row["baseline_mean"] == 1e-12 and row["treatment_mean"] == 4.4e-12 and row["delta"]["mean"] == 3.4e-12


def test_the_changed_line_still_leaves_out_a_task_delta_below_5e7(tmp_path):
    _score_tasks(tmp_path / "b", [4e-7, 0.5, 0.25], 0.25)  # 4e-7 printed as 0.0 before the tasks kept 2 significant digits
    lines = format_compare(compare([tmp_path / "b"], "guidance:none")).splitlines()
    assert "  score changed: review_2 +0.25, review_1 +0.50" in lines


def test_inconclusive_note_prints_a_tiny_mde_at_two_significant_digits():
    row = sign_flip_summary(_pairs_at(1e-12, [3e-12, -2e-12, 1e-12, -1e-12, 2e-12, -3e-12, 1.5e-12, -2.5e-12]))  # #1226
    assert row["mde"] == 2.6e-12
    assert _inconclusive_note({**row, "measure": "gate"}, 1) == (
        "  gate inconclusive: the interval includes 0; an uncorrected t-test estimate puts the effect 80% power detects "
        "at this spread at about ±2.6e-12 (8 tasks), before Holm and not for the sign-flip test")


@pytest.mark.parametrize(("mde", "text"), [(0.0004, "4.0e-04"), (0.0005, "0.001"), (0.0123, "0.012"), (0.474342, "0.474")])
def test_inconclusive_note_keeps_three_decimals_from_0005(mde, text):
    row = {"measure": "score", "n_tasks": 6, "delta": {"lo": -1.0, "hi": 1.0}, "mde": mde}
    assert f"at about ±{text} (6 tasks)," in _inconclusive_note(row, 1)


@pytest.mark.parametrize(("value", "printed"), [(-1e-12, -1e-12), (4e-7, 4e-7), (0.1234567, 0.123457), (0.0, 0.0),
                                                (1.234e-9, 1.2e-9)])
def test_round_keeps_six_places_and_a_sign_where_they_do_not_give_zero(value, printed):
    assert _round(value) == printed
    assert math.copysign(1.0, _round(value)) == math.copysign(1.0, printed)  # a zero stays +0.0, never -0.0
    assert math.copysign(1.0, _round(-0.0)) == 1.0
