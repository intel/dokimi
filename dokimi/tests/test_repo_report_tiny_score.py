# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo report` text table: how a score task's mean is written in the result column."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from dokimi.eval.sign_flip import round_off_zero
from dokimi.repos.report import _format_score, format_report, summarize
from tests.test_repo_compare import _cell


def _result_texts(batch: Path) -> list[str]:
    return re.findall(r"score \S+", format_report(summarize(batch)))


def test_a_mean_near_1e_4_keeps_two_significant_digits(tmp_path):
    batch = tmp_path / "b1"
    for rep in range(8):
        _cell(batch, "t", "guidance:raw", rep, score=1e-4 + rep * 6e-4 / 7)
    texts = _result_texts(batch)
    assert texts == ["score 0.0004"]  # mean of 1e-4 .. 7e-4; 2 decimals would read `score 0.00`


@pytest.mark.parametrize(("score", "text"), [(1e-4, "score 0.0001"), (1e-12, "score 1e-12")])
def test_a_tiny_score_row_fits_the_result_column(tmp_path, score, text):
    batch = tmp_path / "b1"
    _cell(batch, "t", "guidance:raw", 1, score=score)
    summary = summarize(batch)
    assert summary["rows"][0]["score"] == score
    line = next(ln for ln in format_report(summary).splitlines() if "score" in ln and "t " in ln)
    assert f"  {text:<22}  " in line


@pytest.mark.parametrize(("score", "text"), [(4e-5, "score 4e-05"), (1e-12, "score 1e-12")])
def test_a_tiny_score_mean_is_not_rounded_to_zero(tmp_path, score, text):
    batch = tmp_path / "b1"
    for rep in range(3):
        _cell(batch, "t", "guidance:raw", rep, score=score)
    row = summarize(batch)["rows"][0]
    assert row["score"] == round_off_zero(score, 4) == score
    assert _result_texts(batch) == [text]


@pytest.mark.parametrize(
    ("scores", "mean"),
    [([0.12344], 0.1234), ([0.012344], 0.0123), ([0.0, 0.0], 0.0), ([0.2, 0.0], 0.1)],
)
def test_a_mean_four_places_show_as_non_zero_or_zero_is_unchanged(tmp_path, scores, mean):
    batch = tmp_path / "b1"
    for rep, score in enumerate(scores):
        _cell(batch, "t", "guidance:raw", rep, score=score)
    assert summarize(batch)["rows"][0]["score"] == mean


@pytest.mark.parametrize(("cost", "total"), [(4e-5, 0.00012), (1e-12, 0.0)])
def test_a_cost_mean_below_5e_5_is_not_rounded_to_zero(tmp_path, cost, total):
    # Test-narrowed: renamed from test_a_cost_mean_below_5e_5_keeps_its_four_places_while_the_total_keeps_the_sum, which pinned the 0.0 this fixes; the total assert stays.
    # #1440: "Either changes the stored JSON only on rows below 5e-5"; the total keeps its 6 places.
    batch = tmp_path / "b1"
    for rep in range(3):
        _cell(batch, "t", "guidance:raw", rep, cost=cost)
    summary = summarize(batch)
    assert summary["rows"][0]["cost_usd"] == round_off_zero(cost, 4) == cost
    assert summary["total_cost_usd"] == total


@pytest.mark.parametrize(("cost", "text"), [(4e-5, "0.0000"), (4.99e-5, "0.0001")])
def test_the_text_table_prints_the_two_digit_cost_mean_at_four_places(tmp_path, cost, text):
    # #1440: the table formats the stored mean, so 4.99e-5 (stored 5e-05) prints 0.0001 where the 4-place mean printed 0.0000.
    batch = tmp_path / "b1"
    for rep in range(3):
        _cell(batch, "t", "guidance:raw", rep, cost=cost)
    row = next(ln for ln in format_report(summarize(batch)).splitlines() if ln.startswith("t "))
    assert text in row.split()


@pytest.mark.parametrize(("cost", "mean"), [(0.0123456, 0.0123), (0.0, 0.0)])
def test_a_cost_mean_that_four_places_show_as_non_zero_or_zero_is_unchanged(tmp_path, cost, mean):
    batch = tmp_path / "b1"
    for rep in range(3):
        _cell(batch, "t", "guidance:raw", rep, cost=cost)
    assert str(summarize(batch)["rows"][0]["cost_usd"]) == str(mean)


@pytest.mark.parametrize(("score", "text"), [(0.5, "score 0.50"), (0.0, "score 0.00"), (1.0, "score 1.00"),
                                            (0.83, "score 0.83")])
def test_an_ordinary_score_prints_at_two_decimals(tmp_path, score, text):
    batch = tmp_path / "b1"
    _cell(batch, "t", "guidance:raw", 1, score=score)
    assert _result_texts(batch) == [text]


def test_a_negative_tiny_value_keeps_its_sign_and_digits():
    assert [_format_score(v) for v in (-1e-4, -0.5, 0.0)] == ["-0.0001", "-0.50", "0.00"]
