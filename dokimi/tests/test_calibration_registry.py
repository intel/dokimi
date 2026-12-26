# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Every printed interval, p-value and verdict holds its claim (#2046): one property over tests/calibration_registry.py.

A cell of an entry runs on its seeded datasets and fails when its share is short of the claim by more than two
standard errors, unless ``BASELINE`` has its row; a row whose cell holds the claim fails too, so the baseline only
shrinks. Every schema property the name rule matches maps to an entry or to a line of ``NOT_A_STATISTIC``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from tests import calibration_models as m
from tests import calibration_registry as reg

# The rows of BASELINE: delete one here when it leaves; a new row is a cell short of its claim, which needs a reviewer.
BASELINE_ROWS = frozenset({
    "paired_test.runs_in_thirds_interval | 12 tasks, base 0.5", "paired_test.runs_in_thirds_interval | 12 tasks, base 0.9",
    "interaction.interval | 8 tasks, base 0.9", "interaction.interval | 12 tasks, base 0.9",
    "interaction.interval | 8 tasks, base 0.1", "wilson.interval | 5 tasks x 3 runs, rate 0.5, rho 0.5",
    "wilson.interval | 10 tasks x 5 runs, rate 0.5, rho 0.9", "mcnemar.level | 8 tasks x 5 runs, tau 3",
    "mcnemar.level | 12 tasks x 5 runs, tau 1.5", "wilson.interval | 5 trials, rate 0.02",
    "wilson.interval | 5 trials, rate 0.1", "wilson.interval | 8 trials, rate 0.02", "wilson.interval | 8 trials, rate 0.5",
    "retest.floor | 5 items", "mean_ci.interval | 8 values, rubric",
    "cross_judge.score_interval | 5 questions, near 100, steps of 1", "cross_judge.score_interval | 8 questions, near 100, steps of 1",
    "cross_judge.score_interval | 5 questions, near 100, steps of 5", "cross_judge.score_interval | 8 questions, near 100, steps of 5",
})
CASES = list(reg.baseline_cases())
ON_A_PR = [(e, c) for e, c in CASES if not c.weekly]
WEEKLY = [(e, c) for e, c in CASES if c.weekly]
REPO = Path(__file__).resolve().parents[1]


def _id(case: tuple[reg.Entry, reg.Cell]) -> str:
    return f"{case[0].name}-{case[1].label}"


def problems(entry: reg.Entry, cell: reg.Cell, value: float, read: int, baseline: dict[str, str]) -> list[str]:
    """What is wrong with a cell's share; empty when it holds its claim and has no row, or is short and has one."""
    row = f"{entry.name} | {cell.label}"
    limit = reg.bound(entry.claim, read)
    if reg.short(entry, value, read):
        if row in baseline:
            return []
        return [f"{row}: {entry.claim} {value:.4f} over {read} datasets, past the bound {limit:.4f} of a "
                f"{reg.NOMINAL[entry.claim]:.0%} claim: fix the statistic, or give the cell more datasets if it is "
                "at its level and short by chance on these seeds; a row of BASELINE is for a shortfall that stays "
                "and names its issue or the sentence of the docs that states it"]
    if row in baseline:
        return [f"{row}: {entry.claim} {value:.4f} over {read} datasets now holds the claim (bound {limit:.4f}): "
                "remove the row from BASELINE and from BASELINE_ROWS"]
    return []


@pytest.mark.parametrize(("entry", "cell"), ON_A_PR, ids=[_id(c) for c in ON_A_PR])
def test_a_cell_holds_its_claim_or_has_its_baseline_row(entry: reg.Entry, cell: reg.Cell) -> None:
    """#2046: coverage of at least 95%, or a level of at most 5%, within two standard errors of the seeded datasets."""
    value, read = reg.share(entry, cell)
    found = problems(entry, cell, value, read, reg.BASELINE)
    assert not found, "\n".join(found)


@pytest.mark.weekly
@pytest.mark.timeout(1800)
@pytest.mark.parametrize(("entry", "cell"), WEEKLY, ids=[_id(c) for c in WEEKLY])
def test_a_weekly_cell_holds_its_claim_or_has_its_baseline_row(entry: reg.Entry, cell: reg.Cell,
                                                               request: pytest.FixtureRequest) -> None:
    """#2046: the cells too slow for a PR (the sign-flip test at 30 pairs, 16 questions of Holm or a 2x2, the family
    corrections of the 2x2 cells and of McNemar's harnesses), under ``-m weekly``."""
    if "weekly" not in (request.config.getoption("markexpr") or ""):
        pytest.skip("a weekly cell: `pytest -m weekly tests/test_calibration_registry.py` runs it")
    value, read = reg.share(entry, cell)
    found = problems(entry, cell, value, read, reg.BASELINE)
    assert not found, "\n".join(found)


def test_a_scheduled_run_selects_the_weekly_cells() -> None:
    """#2046: a weekly cell skips itself without ``-m weekly``, so the weekly and manual runs of ci.yml must pass it."""
    ci = yaml.safe_load((REPO.parent / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = [s for s in ci["jobs"]["test"]["steps"] if "-m weekly" in s.get("run", "")]
    assert len(steps) == 1
    assert "tests/test_calibration_registry.py" in steps[0]["run"]
    assert "schedule" in steps[0]["if"] and "workflow_dispatch" in steps[0]["if"]
    assert "pull_request" not in steps[0]["if"]


def test_the_baseline_only_shrinks() -> None:
    """#2046 step 3: the rows are pinned, so swapping one row for another is an edit of this test too."""
    rows = set(reg.BASELINE)
    assert rows == BASELINE_ROWS, (
        f"new rows {sorted(rows - BASELINE_ROWS)}, gone {sorted(BASELINE_ROWS - rows)}: delete a row from BASELINE_ROWS "
        "when it leaves; a new row is a cell short of its claim, which needs a reviewer's say")


def _quoted(reason: str) -> list[tuple[str, str]]:
    """The ``"sentence" (path)`` quotes of a reason."""
    return re.findall(r'"([^"]+)" \(([\w./-]+)\)', reason)


def test_every_baseline_row_names_a_cell_and_a_reason_it_can_be_checked_by() -> None:
    """#2046 step 3: a box row names its box and closed issue; a documented row quotes a sentence that is in its file."""
    cells = {f"{e.name} | {c.label}" for e, c in CASES}
    stale = []
    for row, reason in reg.BASELINE.items():
        quotes = _quoted(reason)
        if row not in cells:
            stale.append(f"{row}: names no cell of an entry")
        elif not reason.startswith(reg.LABELS):
            stale.append(f"{row}: the reason starts with none of {', '.join(reg.LABELS)}")
        elif reason.startswith("#2046 box") and not re.search(r"#(2114|2116|2118|2119)\b", reason):
            stale.append(f"{row}: a box row names the closed issue of its box")
        elif reason.startswith("documented:") and not quotes:
            stale.append(f'{row}: a documented row quotes its sentence as "..." (path)')
        stale += [f"{row}: {path} does not say {text!r}" for text, path in quotes
                  if " ".join(text.split()) not in " ".join((REPO / path).read_text(encoding="utf-8").split())]
    assert not stale, "\n".join(stale)


def test_every_entry_names_a_function_the_package_defines_and_unique_cells() -> None:
    """#2046 step 1: the function, the place it is printed, a model and a claim, each cell once."""
    names = [e.name for e in reg.ENTRIES]
    assert len(set(names)) == len(names)
    for entry in reg.ENTRIES:
        module, function = entry.function.split(" ")[:2]
        source = (REPO / "dokimi" / module).read_text(encoding="utf-8")
        assert re.search(rf"^\s*def {function.split('.')[-1]}\(", source, re.M), f"{entry.name}: no {function} in {module}"
        assert entry.printed and entry.model and entry.claim in reg.NOMINAL
        labels = [c.label for c in entry.cells]
        assert len(set(labels)) == len(labels), f"{entry.name}: a cell label twice"
        assert any(not c.weekly for c in entry.cells), f"{entry.name}: no cell runs on a PR"


def test_the_descriptive_statistics_name_functions_the_package_defines() -> None:
    """#2046: the two figures that state no level are named by a function that still exists."""
    for name in reg.DESCRIPTIVE:
        module, function = name.split(" ")
        assert f"def {function}(" in (REPO / "dokimi" / module).read_text(encoding="utf-8"), name


@pytest.mark.parametrize(("claim", "limit"), [("coverage", 0.928), ("level", 0.072)])
def test_the_bound_is_two_standard_errors_of_a_share_at_the_claim(claim: reg.Claim, limit: float) -> None:
    """#2046 "the check": below 0.928 for coverage, above 0.072 for a level, at 400 datasets."""
    assert reg.bound(claim, 400) == pytest.approx(limit, abs=5e-4)


# ── a statistic with no entry ──────────────────────────────────────────────────────────────────────────────────────

def test_every_schema_statistic_has_an_entry_or_a_line() -> None:
    """#2046 step 4: a property the name rule matches maps to an entry in FIELDS or to a line of NOT_A_STATISTIC."""
    missing = [f"{f}: add the entry that simulates it to FIELDS, or a line of NOT_A_STATISTIC with the reason it "
               "states no level" for f in reg.matched_fields() if f not in reg.FIELDS and f not in reg.NOT_A_STATISTIC]
    assert not missing, "\n".join(missing)


def test_a_field_or_a_line_that_names_no_property_or_no_entry_is_stale() -> None:
    """#2046 step 4: the other direction, and an entry name that is gone."""
    matched = set(reg.matched_fields())
    stale = [f"{f}: no schema property of that path matches the name rule" for f in (*reg.FIELDS, *reg.NOT_A_STATISTIC)
             if f not in matched]
    stale += [f"{f}: names no entry {name!r}" for f, names in reg.FIELDS.items() for name in names if name not in reg.BY_NAME]
    stale += [f"{f}: in FIELDS and in NOT_A_STATISTIC" for f in reg.FIELDS if f in reg.NOT_A_STATISTIC]
    assert not stale, "\n".join(stale)


@pytest.mark.parametrize("name", ["ci", "ci95", "ci95_added", "ci_lo", "ci_hi", "pass_rate_ci", "pass_rate_ci95", "p",
                                  "p_exact", "p_holm", "p_value", "significant", "significant_adjusted", "noise_floor",
                                  "degraded_within_noise", "added_net_of_noise", "added_beyond_noise",
                                  "accuracy_interval", "floor",
                                  "n_below_floor", "verdict", "failed"])
def test_the_name_rule_matches_the_names_of_a_statistic(name: str) -> None:
    assert reg.NAME_RULE.fullmatch(name)


@pytest.mark.parametrize("name", ["path", "prompt", "ci_confidence", "ci_method", "pass_rate", "top", "proxy", "cip",
                                  "noise", "verdicts", "failed_runs"])
def test_the_name_rule_leaves_other_names(name: str) -> None:
    assert not reg.NAME_RULE.fullmatch(name)


def test_the_walk_reads_defs_items_and_nested_properties(tmp_path: Path) -> None:
    """#2046 step 4: recursive, so a statistic under ``$defs`` or in an array of objects is found."""
    schema = {"properties": {"rows": {"type": "array", "items": {"properties": {"p": {}, "path": {}}}},
                             "summary": {"properties": {"ci": {"$ref": "#/$defs/pair"}}}},
              "$defs": {"pair": {"properties": {"lo": {}, "p_holm": {}}}}, "examples": [{"properties": {"p": {}}}]}
    (tmp_path / "x.v1.json").write_text(json.dumps(schema), encoding="utf-8")
    assert reg.matched_fields(tmp_path) == ["x.v1.json:rows[].p", "x.v1.json:summary.ci", "x.v1.json:$pair.p_holm"]


# ── degenerate samples ─────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("case", reg.DEGENERATE, ids=[f"{c.entry}-{c.sample}" for c in reg.DEGENERATE])
def test_a_degenerate_sample_gives_what_it_gives_today(case: reg.Degenerate) -> None:
    """#2046 step 5: all values equal, every pair tied, no success; the value each function returns is pinned."""
    assert case.call() == case.expected


def test_every_entry_has_a_degenerate_sample() -> None:
    """#2046 step 5."""
    assert {c.entry for c in reg.DEGENERATE} == set(reg.BY_NAME)


def test_an_interval_open_at_both_ends_leaves_its_dataset_out() -> None:
    """#2046: every delta tied prints no interval; such a dataset is not read, rather than counted as covering."""
    assert m.covers(None, None, 0.0) is None
    assert m.covers(None, 0.1, 0.0) is True and m.covers(0.1, None, 0.0) is False
    assert m.draw_pass_fail_interval({"n": 8, "base": 0.9, "effect": 1.0, "runs": 1}, 4) is None
    assert m.draw_interaction_pass_fail({"n": 8, "base": 0.9, "effect": 1.0}, 1) is None


def test_the_truth_of_a_2x2_pass_fail_cell_follows_its_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2046: the contrast is E[p(z+2e) - 2p(z+e) + p(z)] at any effect, -0.0384 at 1 and a base of 0.9, 0 at none."""
    assert m.logit_interaction(0.9, 1.0) == pytest.approx(-0.0384, abs=5e-5)
    assert m.logit_interaction(0.9, 0.0) == pytest.approx(0.0, abs=1e-12)
    truths: list[float] = []
    monkeypatch.setattr(m, "covers", lambda lo, hi, truth: truths.append(truth))
    m.draw_interaction_pass_fail({"n": 8, "base": 0.9, "effect": 0.5}, 0)
    assert truths == [pytest.approx(m.logit_interaction(0.9, 0.5))] and truths[0] < -0.005


# ── the test's own messages ─────────────────────────────────────────────────────────────────────────────────────────

ENTRY = reg.Entry("t.entry", "f.py f", "cmd: field", "a model", "coverage", lambda p, s: True, (reg.Cell("8 pairs", {}),))
CELL = ENTRY.cells[0]


def test_a_short_cell_with_no_row_names_the_cell_the_share_and_the_ways_out() -> None:
    (message,) = problems(ENTRY, CELL, 0.90, 400, {})
    assert message.startswith("t.entry | 8 pairs: coverage 0.9000 over 400 datasets, past the bound 0.9282")
    assert "fix the statistic" in message and "more datasets" in message and "a row of BASELINE" in message


def test_a_row_whose_cell_holds_its_claim_says_remove_the_row() -> None:
    (message,) = problems(ENTRY, CELL, 0.95, 400, {"t.entry | 8 pairs": "#2046 box"})
    assert "now holds the claim" in message and "remove the row" in message


def test_a_short_cell_with_its_row_and_a_cell_that_holds_with_none_pass() -> None:
    assert problems(ENTRY, CELL, 0.90, 400, {"t.entry | 8 pairs": "#2046 box"}) == []
    assert problems(ENTRY, CELL, 0.95, 400, {}) == []
    level = reg.Entry("t.level", "f.py f", "c", "m", "level", ENTRY.draw, ENTRY.cells)
    assert len(problems(level, CELL, 0.08, 400, {})) == 1 and problems(level, CELL, 0.06, 400, {}) == []
