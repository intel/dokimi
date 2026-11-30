# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A usage row whose numbers are not finite, or are past the float range, counts as unknown.

``json.loads`` reads ``NaN``, ``Infinity`` and integers of any size, so a provider row can carry
them. The cost accumulators must not crash on them (``int(inf)`` and ``float(10 ** 400)`` raise
``OverflowError``) and must not let them poison a dollar total (a ``nan`` or ``inf`` price). Such a
number is unknown: an unpriced call, or a count of zero (or one call, for ``n_calls``).
"""

from __future__ import annotations

import math

import pytest

from dokimi import tool_preference as tp
from dokimi.metrics.usage import UsageRecord
from dokimi.spend import Spend, SpendCap, SpendCapReached

HUGE = 10 ** 400
BAD_NUMBERS = [math.nan, math.inf, -math.inf, HUGE, -HUGE]


@pytest.mark.parametrize("bad", [*BAD_NUMBERS, -1.0])
def test_a_non_finite_or_huge_price_makes_the_call_unpriced_not_nan_or_raising(bad):
    spend = Spend.of([UsageRecord(prompt_tokens=10, cost_usd=0.25),
                      UsageRecord(prompt_tokens=10, cost_usd=bad)])
    assert spend.calls == 2
    assert spend.unpriced_calls == 1
    assert spend.usd is None
    assert spend.known_usd == 0.25
    assert spend.spent_usd == 0.25


def test_a_negative_price_stops_a_capped_run_instead_of_lowering_its_spend():
    cap = SpendCap(1.0)
    with pytest.raises(SpendCapReached) as stop:
        cap.record(UsageRecord(cost_usd=-100.0), "m")
    assert stop.value.reason == "no_price"
    assert cap.spent_usd == 0.0


@pytest.mark.parametrize("bad", [math.inf, -math.inf, math.nan, HUGE])
def test_a_non_finite_or_huge_token_count_is_unknown_not_a_crash(bad):
    spend = Spend.of([UsageRecord(prompt_tokens=bad, completion_tokens=3, total_tokens=bad,
                                  cost_usd=0.5)])
    assert spend.calls == 1
    assert spend.unpriced_calls == 0
    assert spend.usd == 0.5
    assert spend.prompt_tokens == 0
    assert spend.total_tokens == 0
    assert spend.completion_tokens == 3


@pytest.mark.parametrize("bad", [math.inf, math.nan, HUGE])
def test_a_non_finite_n_calls_counts_one_call(bad):
    spend = Spend.of([UsageRecord(n_calls=bad, cost_known_calls=1, cost_usd=0.5)])
    assert spend.calls == 1
    assert spend.usd == 0.5


@pytest.mark.parametrize("bad", [math.inf, math.nan, HUGE])
def test_a_non_finite_n_calls_with_no_priced_count_is_unpriced(bad):
    spend = Spend.of([UsageRecord(n_calls=bad, cost_usd=0.5)])
    assert spend.calls == 1
    assert spend.unpriced_calls == 1
    assert spend.usd is None


def test_a_non_finite_priced_calls_count_leaves_the_row_unpriced():
    spend = Spend.of([UsageRecord(n_calls=2, cost_usd=0.5, cost_known_calls=math.inf)])
    assert spend.calls == 2
    assert spend.unpriced_calls == 2
    assert spend.usd is None


def test_finite_numbers_are_summed_as_before():
    spend = Spend.of([UsageRecord(prompt_tokens=10, cost_usd=0.25, n_calls=2),
                      UsageRecord(prompt_tokens="7", cost_usd=1e-3)])
    assert spend.calls == 3
    assert spend.unpriced_calls == 0
    assert spend.prompt_tokens == 17
    assert spend.usd == pytest.approx(0.251)


@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_a_tool_preference_call_with_a_non_finite_or_huge_cost_is_unknown(bad):
    assert tp._cost({"cost_usd": bad}) is None


@pytest.mark.parametrize("good, expected", [(0, 0.0), (0.25, 0.25), (3, 3.0)])
def test_a_tool_preference_call_with_a_finite_cost_keeps_it(good, expected):
    assert tp._cost({"cost_usd": good}) == expected


@pytest.mark.parametrize("bad", [-1.0, True, "0.5", None])
def test_a_tool_preference_call_with_a_negative_bool_or_text_cost_is_unknown(bad):
    assert tp._cost({"cost_usd": bad}) is None


def test_a_tool_preference_call_with_no_usage_is_unknown():
    assert tp._cost(None) is None
