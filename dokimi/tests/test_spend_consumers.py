# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The cost totals model-compare pools over replicates and the tool-preference probe sums (#229 P2-7).

The arms ``cost_summary`` of the same calls is the reference for a pooled row: replicates pooled
are one run of all their calls. The probe's ``usage`` block counts one call per result with usage.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from dokimi import tool_preference as tp
from dokimi.eval.arm_summary import cost_summary
from dokimi.metrics.usage import UsageRecord
from dokimi.report.model_compare import generate_section_report, pool_cost_summaries
from tests.test_model_compare import _costed_run, _resource_row

PRICED = UsageRecord(prompt_tokens=10, completion_tokens=2, total_tokens=12, cache_read_tokens=4, cost_usd=0.25)
PRICED_2 = UsageRecord(prompt_tokens=5, completion_tokens=1, total_tokens=6, cost_usd=0.125)
UNPRICED = UsageRecord(prompt_tokens=3, completion_tokens=1, total_tokens=4)
SPEND_FIELDS = ("total_cost_usd", "cost_known_n", "total_llm_calls", "prompt_tokens", "completion_tokens",
                "total_tokens")
_IDS = itertools.count()


def _answers(*usages: UsageRecord, latency: float = 1.0) -> list[dict]:
    return [{"question_id": f"q{next(_IDS)}", "arms": {"skill": {"metrics": u.with_latency(latency).as_metrics_dict()}}}
            for u in usages]


def _spend_part(row: dict) -> dict:
    return {f: row[f] for f in SPEND_FIELDS}


# ── report/model_compare.py: pool_cost_summaries ──────────────────────────────────────────

def test_pooled_replicates_total_what_one_run_of_all_their_calls_would():
    first, second = _answers(PRICED, UNPRICED), _answers(PRICED_2, PRICED_2 + UNPRICED, latency=3.0)
    pooled = pool_cost_summaries([cost_summary(first), cost_summary(second)])["skill"]
    assert _spend_part(pooled) == _spend_part(cost_summary(first + second)["skill"])
    assert pooled == {"n": 4, "total_cost_usd": 0.5, "cost_known_n": 3, "total_llm_calls": 5,
                      "prompt_tokens": 26, "completion_tokens": 6, "total_tokens": 32,
                      "mean_latency_sec": 2.0, "cache_hit_ratio": pytest.approx(0.3077 / 2)}


def test_a_replicate_with_no_priced_call_pools_as_unpriced_calls():
    first, second = _answers(PRICED), _answers(UNPRICED)
    pooled = pool_cost_summaries([cost_summary(first), cost_summary(second)])["skill"]
    assert _spend_part(pooled) == _spend_part(cost_summary(first + second)["skill"])
    assert _spend_part(pooled) == {"total_cost_usd": 0.25, "cost_known_n": 1, "total_llm_calls": 2,
                                   "prompt_tokens": 13, "completion_tokens": 3, "total_tokens": 16}


@pytest.mark.parametrize("missing", [{}, None])
def test_a_replicate_without_the_arm_leaves_every_pooled_total_unknown(missing):
    for summaries in ([cost_summary(_answers(PRICED)), missing], [missing, cost_summary(_answers(PRICED))]):
        assert pool_cost_summaries(summaries) == {"skill": {
            **dict.fromkeys(("n", *SPEND_FIELDS)), "mean_latency_sec": None, "cache_hit_ratio": None}}


@pytest.mark.parametrize("count", ["completion_tokens", "cost_known_n"])
def test_a_replicate_lacking_one_count_leaves_only_that_pooled_total_unknown(count):
    lacking = cost_summary(_answers(PRICED_2))
    del lacking["skill"][count]
    pooled = pool_cost_summaries([cost_summary(_answers(PRICED)), lacking])["skill"]
    assert _spend_part(pooled) == {"total_cost_usd": 0.375, "cost_known_n": 2, "total_llm_calls": 2,
                                   "prompt_tokens": 15, "completion_tokens": 3, "total_tokens": 18, count: None}
    assert pooled["n"] == 2


def test_a_replicate_lacking_a_token_count_keeps_the_priced_subtotal_beside_an_unpriced_one():
    unpriced, lacking = _costed_run(None), _costed_run(2.0)
    unpriced["cost_summary"]["baseline"]["cost_known_n"] = 0
    del lacking["cost_summary"]["baseline"]["completion_tokens"]
    runs = [("rep1", _costed_run(1.0)), ("rep2", unpriced), ("rep3", lacking)]
    pooled = pool_cost_summaries([data["cost_summary"] for _, data in runs])["baseline"]
    assert _spend_part(pooled) == {"total_cost_usd": 3.0, "cost_known_n": 8, "total_llm_calls": 12,
                                   "prompt_tokens": 300, "completion_tokens": None, "total_tokens": 450}
    text = "\n".join(generate_section_report(runs, ["rep1", "rep2", "rep3"], "Golden", pool_replicates=True))
    assert _resource_row(text, "rep[n=3]").startswith("| **rep[n=3]** | $3.0000 (8/12) | 300 | \u2014 | 450 |")


def test_a_replicate_whose_call_count_is_a_bool_pools_as_one_lacking_a_count():
    # true is no count: the row is not read as a Spend, so its missing dollars are not taken for unpriced calls.
    unpriced = cost_summary(_answers(UNPRICED))
    unpriced["skill"]["total_llm_calls"] = True
    pooled = pool_cost_summaries([cost_summary(_answers(PRICED)), unpriced])["skill"]
    assert {f: pooled[f] for f in SPEND_FIELDS[:3]} == {"total_cost_usd": None, "cost_known_n": 1, "total_llm_calls": 2}


def test_no_replicate_has_no_pooled_arm():
    assert pool_cost_summaries([]) == {}
    assert pool_cost_summaries([None, {}]) == {}


# ── tool_preference.py: payload()["usage"] ───────────────────────────────────────────────

@pytest.fixture
def doc():
    path = Path(__file__).resolve().parent / "fixtures" / "tool_preference" / "groups.json"
    return tp.load_groups(json.loads(path.read_text(encoding="utf-8")))


def _billed_error(usage):
    exc = RuntimeError("parse failed after the reply")
    exc.usage = usage  # type: ignore[attr-defined]
    return exc


#: What the probe's caller returns, call by call; an exception is raised. Past the list a call returns no usage.
REPLIES = [
    {"usage": PRICED.as_metrics_dict()},
    {"usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost_usd": None}},
    {"usage": {"prompt_tokens": 2, "completion_tokens": 1, "cost_usd": float("nan")}},
    {"usage": {"prompt_tokens": 2, "completion_tokens": 1, "cost_usd": -1.0}},
    {"usage": {"prompt_tokens": 2, "completion_tokens": 1, "cost_usd": "0.01"}},
    {"usage": {"prompt_tokens": 5, "completion_tokens": 1, "cost_usd": 0.125, "n_calls": 3}},
    {"usage": "n/a"},
    _billed_error({"prompt_tokens": 1, "completion_tokens": 1, "cost_usd": 0.5}),
    _billed_error(None),
    ConnectionError("refused before any reply"),
]


def _probe_usage(doc, replies) -> dict:
    items = tp.build_items(doc, ["assertive"])
    assert len(items) > len(replies)
    pending = iter(replies)

    def call(item):
        reply = next(pending, {})
        if isinstance(reply, Exception):
            raise reply
        return {"called": [], **reply}

    results = tp.run_probe(items, call, reps=1, concurrency=1)
    return tp.payload(doc, items, results, model="m", provider="openai", reps=1, factors=["assertive"],
                      max_tokens=64)["usage"]


def test_the_probe_usage_counts_one_call_per_result_with_usage_and_sums_the_priced_ones(doc):
    # PRICED, the 0.125 row (its n_calls ignored) and the billed error are priced; the cost-less,
    # nan, negative and string costs are not; "n/a", no usage and the refused call are not counted.
    assert _probe_usage(doc, REPLIES) == {
        "n_calls": 7, "prompt_tokens": 25, "completion_tokens": 8, "cost_usd": 0.875, "cost_known_calls": 3}


def test_the_probe_usage_of_no_priced_call_has_no_dollar_total(doc):
    assert _probe_usage(doc, [{"usage": {"prompt_tokens": 3, "completion_tokens": 1}}]) == {
        "n_calls": 1, "prompt_tokens": 3, "completion_tokens": 1, "cost_usd": None, "cost_known_calls": 0}
    assert _probe_usage(doc, []) == {
        "n_calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": None, "cost_known_calls": 0}


def test_the_probe_usage_reads_a_provider_count_as_spend_reads_it(doc):
    # A provider may send a count as a string (spend._count); one past the float range is no count.
    replies = [{"usage": {"prompt_tokens": "12", "completion_tokens": None, "cost_usd": 0.5}},
               {"usage": {"prompt_tokens": float("inf"), "completion_tokens": 10 ** 400, "cost_usd": 0.25}}]
    assert _probe_usage(doc, replies) == {
        "n_calls": 2, "prompt_tokens": 12, "completion_tokens": 0, "cost_usd": 0.75, "cost_known_calls": 2}


def test_the_probe_usage_reads_a_missing_token_count_as_zero(doc):
    replies = [{"usage": {"completion_tokens": 2, "cost_usd": 0.5}}, {"usage": {"prompt_tokens": 3, "cost_usd": 0.25}}]
    assert _probe_usage(doc, replies) == {
        "n_calls": 2, "prompt_tokens": 3, "completion_tokens": 2, "cost_usd": 0.75, "cost_known_calls": 2}


def test_the_probe_usage_truncates_a_fractional_token_count_as_spend_does(doc):
    # Spend reads a count with int() at every #229 P2-7 site; a string that is not a whole number is no count.
    replies = [{"usage": {"prompt_tokens": 12.7, "completion_tokens": "2.5", "cost_usd": 0.5}}]
    assert _probe_usage(doc, replies) == {
        "n_calls": 1, "prompt_tokens": 12, "completion_tokens": 0, "cost_usd": 0.5, "cost_known_calls": 1}
