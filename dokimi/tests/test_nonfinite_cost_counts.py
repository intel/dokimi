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


def _probe_cost(usage):
    """One probe call's dollars, as its ``usage`` block and its ``--max-usd`` meter read them."""
    return Spend.of([tp._call_usage(usage)]).usd


@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_a_tool_preference_call_with_a_non_finite_or_huge_cost_is_unknown(bad):
    assert _probe_cost({"cost_usd": bad}) is None


@pytest.mark.parametrize("good, expected", [(0, 0.0), (0.25, 0.25), (3, 3.0)])
def test_a_tool_preference_call_with_a_finite_cost_keeps_it(good, expected):
    assert _probe_cost({"cost_usd": good}) == expected


@pytest.mark.parametrize("bad", [-1.0, True, "0.5", None])
def test_a_tool_preference_call_with_a_negative_bool_or_text_cost_is_unknown(bad):
    assert _probe_cost({"cost_usd": bad}) is None


def test_a_tool_preference_call_with_no_usage_is_unknown():
    assert _probe_cost(None) is None


# A dollar sum past the float range (two finite prices of 1.5e308) and a nan or infinite
# cost inside UsageRecord.__add__ are unknown, not inf or nan: the same rule as a bad price.
PRICE_PAST_HALF_RANGE = 1.5e308


def test_finite_prices_whose_sum_passes_the_float_range_leave_the_second_call_unpriced():
    spend = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE),
                      UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)])
    assert spend.calls == 2
    assert spend.unpriced_calls == 1
    assert spend.usd is None
    assert math.isfinite(spend.spent_usd)
    assert spend.known_usd == PRICE_PAST_HALF_RANGE


def test_dollar_sums_across_two_spends_past_the_float_range_are_unknown():
    left = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)])
    right = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)])
    total = left + right
    assert total.usd is None
    assert total.known_usd is None
    assert total.unpriced_calls == 2
    assert math.isfinite(total.spent_usd)


def test_a_replayed_call_stays_priced_when_a_dollar_sum_passes_the_float_range():
    left = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE), UsageRecord(replayed=True)])
    right = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)])
    total = left + right
    assert total.replayed_calls == 1
    assert total.unpriced_calls == 2
    assert total.usd is None


def test_a_call_already_unpriced_is_counted_once_when_a_dollar_sum_passes_the_float_range():
    left = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE), None])
    right = Spend.of([UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)])
    total = left + right
    assert (total.calls, total.unpriced_calls, total.priced_calls) == (3, 3, 0)
    assert total.known_usd is None


@pytest.mark.parametrize("bad", [*BAD_NUMBERS, -1.0])
def test_a_usage_sum_with_an_invalid_cost_keeps_the_other_price(bad):
    total = UsageRecord(cost_usd=bad, prompt_tokens=4) + UsageRecord(cost_usd=0.5, prompt_tokens=6)
    assert total.cost_usd == 0.5
    assert total.priced_calls == 1
    assert total.n_calls == 2
    assert total.prompt_tokens == 10
    spend = Spend.of([total])
    assert spend.usd is None
    assert spend.known_usd == 0.5
    assert spend.unpriced_calls == 1


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_a_usage_sum_of_two_non_finite_costs_is_unpriced_not_nan(bad):
    total = UsageRecord(cost_usd=bad) + UsageRecord(cost_usd=bad)
    assert total.cost_usd is None
    assert total.priced_calls == 0
    assert total.n_calls == 2


def test_a_usage_sum_whose_cost_passes_the_float_range_is_unpriced():
    total = UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE) + UsageRecord(cost_usd=PRICE_PAST_HALF_RANGE)
    assert total.cost_usd is None
    assert total.priced_calls == 0
    assert total.n_calls == 2


def test_a_usage_sum_of_finite_costs_is_summed_as_before():
    total = UsageRecord(cost_usd=0.25) + UsageRecord(cost_usd=None) + UsageRecord(cost_usd=0.5)
    assert total.cost_usd == 0.75
    assert total.priced_calls == 2


def test_a_zero_price_is_known_in_a_usage_sum():
    total = UsageRecord(cost_usd=0.0) + UsageRecord(cost_usd=None)
    assert total.cost_usd == 0.0
    assert total.priced_calls == 1
