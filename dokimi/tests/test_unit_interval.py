# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The interval of a mean over questions, skills or groups (#2312): never zero-width at equal values, never short.

The simulated coverage is in tests/calibration_registry.py; here is what each command stores and prints.
"""

from __future__ import annotations

import pytest

from dokimi.eval import stats
from dokimi.eval.unit_interval import share_ci, share_delta_ci
from tests.calibration_units import checklist_report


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


def test_a_share_delta_is_open_with_one_unit_or_no_change() -> None:
    """#2045, #2312: a paired row that measured no change has open ends, not a zero-width interval at 0."""
    tied = {"mean": 0.0, "lo": None, "hi": None, "n": 5, "method": "none"}
    assert share_delta_ci([0.5] * 5, [0.5] * 5, 2) == tied
    assert share_delta_ci([1.0], [0.0], 4) == {"mean": 1.0, "lo": None, "hi": None, "n": 1, "method": "none"}
    # gains and losses that cancel are a change
    assert share_delta_ci([1.0, 0.0], [0.0, 1.0], 1)["method"] == "tango_score"


def test_a_share_delta_of_one_answer_a_unit_reads_a_half_at_two_runs() -> None:
    """#2312: one checklist point scored 0.5 is neither 0 nor 1; the row still takes the score interval, at 2 runs."""
    treat, base = [1.0, 1.0, 0.5, 1.0, 1.0], [0.0, 0.5, 0.5, 0.0, 1.0]
    one = share_delta_ci(treat, base, 1)
    assert one == share_delta_ci(treat, base, 2)
    assert one["method"] == "tango_score_clustered" and one["lo"] < one["mean"] == 0.5 < one["hi"]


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


def test_a_checklist_delta_reads_the_fewest_scored_points_of_either_arm() -> None:
    """#2312: the delta's counts take the fewest scored points behind a coverage, an unanswered point not counted."""
    half, third = [1.0] * 3 + [0.0] * 3, [1.0, 0.0, 0.0]
    rows = [{"base": half, "arm": half}, {"base": third, "arm": [1.0, 1.0, 0.0]}, {"base": half, "arm": [1.0] * 4 + [0.0] * 2},
            {"base": [1.0] + [0.0] * 5, "arm": half}, {"base": half, "arm": half}]
    report = checklist_report(rows)
    treat, base = [0.5, 2 / 3, 4 / 6, 0.5, 0.5], [0.5, 1 / 3, 0.5, 1 / 6, 0.5]

    def delta() -> dict:
        return report.summary()["arms"]["arm"]["vs_baseline"]["delta"]

    three = share_delta_ci(treat, base, 3)
    assert delta() == three != share_delta_ci(treat, base, 6)
    report.verdicts["q9"] = {"arm": report.verdicts["q1"]["arm"][:1]}  # not in the baseline: no pair, no count
    assert delta() == three
    report.verdicts["q1"]["base"][2].covered = None  # 2 of the 3 scored: 1 of 2 covered
    base[1] = 0.5
    assert delta() == share_delta_ci(treat, base, 2) != share_delta_ci(treat, base, 3)


def test_a_checklist_with_no_scored_point_prints_no_interval() -> None:
    """#2312: an arm whose every reply was lost has no coverage; the table prints dashes."""
    report = checklist_report([{"base": [1.0]}])
    report.verdicts["q0"]["base"][0].absent = None
    assert report.summary()["arms"]["base"]["coverage"] == {"mean": None, "lo": None, "hi": None, "n": 0, "method": "none"}
    assert "| `base` | - | [-, -] |" in report.format_markdown()
