# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""SpendCap reserves the list-price estimate of each call in flight, and names the leaf's own cap hint.

Part of #94 (F1b, spend: paid-guards slice 4, the leftovers of #1576).
"""

from __future__ import annotations

import pytest

from dokimi import llm_pricing
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty.client import NestedSpendCap
from dokimi.questions.metered import MeteredCalls
from dokimi.spend import SpendCap, SpendCapReached


def _usage(cost: float) -> UsageRecord:
    return UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=cost)


def test_calls_in_flight_cannot_pass_the_cap_together():
    cap = SpendCap(1.0)
    cap.before_call("m", reserve_usd=0.4)
    cap.before_call("m", reserve_usd=0.4)  # 0.8 reserved: fits
    with pytest.raises(SpendCapReached) as stop:
        cap.before_call("m", reserve_usd=0.4)  # 1.2 would pass the cap before any of the three has finished
    assert stop.value.reason == "spend_cap"
    assert cap.spent_usd == 0.0


def test_a_finished_call_gives_its_reservation_back():
    cap = SpendCap(1.0)
    cap.before_call("m", reserve_usd=0.4)
    cap.before_call("m", reserve_usd=0.4)
    cap.record(_usage(0.1), "m", reserve_usd=0.4)  # paid 0.1, reservation released
    # 0.1 spent, one 0.4 still in flight: a new 0.4 fits; a second one would not
    cap.before_call("m", reserve_usd=0.4)
    with pytest.raises(SpendCapReached):
        cap.before_call("m", reserve_usd=0.4)
    assert cap.spent_usd == pytest.approx(0.1)


def test_a_failed_call_gives_its_reservation_back():
    cap = SpendCap(1.0)
    cap.before_call("m", reserve_usd=0.6)
    cap.release_usd(0.6)  # the call raised: nothing was paid, nothing stays reserved
    assert cap.reserved_usd == pytest.approx(0.0)
    cap.before_call("m", reserve_usd=0.6)  # fits again: the first reservation is gone
    assert cap.reserved_usd == pytest.approx(0.6)


def test_reservation_is_not_taken_without_a_usd_cap():
    cap = SpendCap(None, max_calls=5)
    cap.before_call("m", reserve_usd=99.0)
    assert cap.reserved_usd == 0.0
    assert cap.spent_usd == 0.0


def test_default_hint_names_no_leaf_flag():
    cap = SpendCap(0.01, spent_usd=0.02)
    with pytest.raises(SpendCapReached) as stop:
        cap.before_call("m")
    assert str(stop.value).endswith("Raise --max-usd, or measure less")
    assert "--tier" not in str(stop.value) and "--max-atoms" not in str(stop.value)


def test_leaf_hint_is_used_as_given():
    hint = "measure less (a lower --max-atoms)"
    cap = SpendCap(0.01, spent_usd=0.02, measure_less=hint)
    with pytest.raises(SpendCapReached) as stop:
        cap.before_call("m")
    assert str(stop.value).endswith(f"Raise --max-usd, or {hint}")


def test_metered_calls_reserve_the_list_price_while_the_call_runs(monkeypatch):
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *_a, **_k: 0.25)
    cap = SpendCap(1.0)
    seen: dict = {}

    def call(prompt, model, provider):
        seen["reserved"] = cap.reserved_usd  # observed while the call is in flight
        return "ok", _usage(0.2)

    meter = MeteredCalls("m", "openai", cap, reply_tokens=400)
    assert meter("a prompt", call) == "ok"
    assert seen["reserved"] == pytest.approx(0.25)
    assert cap.reserved_usd == pytest.approx(0.0)
    assert cap.spent_usd == pytest.approx(0.2)


def test_metered_calls_give_the_reservation_back_when_the_call_raises(monkeypatch):
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *_a, **_k: 0.25)
    cap = SpendCap(1.0)

    def call(prompt, model, provider):
        raise RuntimeError("provider down")

    meter = MeteredCalls("m", "openai", cap, reply_tokens=400)
    with pytest.raises(RuntimeError):
        meter("a prompt", call)
    assert cap.reserved_usd == pytest.approx(0.0)


def test_metered_calls_without_a_cap_price_nothing(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("priced without a cap")

    monkeypatch.setattr(llm_pricing, "list_cost_usd", boom)
    meter = MeteredCalls("m", "openai", None, reply_tokens=400)
    assert meter("p", lambda prompt, model, provider: ("ok", _usage(0.0))) == "ok"


@pytest.mark.parametrize(("limit", "estimates"), [(0.3, (0.1, 0.2)), (0.0003, (0.0001,) * 3)])
def test_reservations_fit_when_their_total_equals_the_cap(limit, estimates):
    cap = SpendCap(limit)
    for estimate in estimates:
        cap.before_call("m", reserve_usd=estimate)
    assert cap.reserved_usd == limit
    with pytest.raises(SpendCapReached):
        cap.before_call("m", reserve_usd=estimates[-1])
    for estimate in estimates:
        cap.release_usd(estimate)
    assert cap.reserved_usd == 0


def test_failed_nested_call_releases_both_reservations():
    parent = SpendCap(1.0)
    child = NestedSpendCap(1.0, parent=parent)
    child.before_call("m", reserve_usd=0.6)
    child.release_usd(0.6)
    assert parent.reserved_usd == child.reserved_usd == 0
    child.before_call("m", reserve_usd=0.6)
    assert parent.reserved_usd == child.reserved_usd == 0.6


def test_settled_cost_and_next_reservation_fit_the_cap_exactly():
    cap = SpendCap(0.4)
    for cost in (0.1, 0.2):
        cap.before_call("m", reserve_usd=cost)
        cap.record(_usage(cost), "m", reserve_usd=cost)
    cap.before_call("m", reserve_usd=0.1)
    assert cap.reserved_usd == 0.1
    with pytest.raises(SpendCapReached):
        cap.before_call("m", reserve_usd=0.00000000000000001)
    cap.record(_usage(0.1), "m", reserve_usd=0.1)
    assert cap.spent
