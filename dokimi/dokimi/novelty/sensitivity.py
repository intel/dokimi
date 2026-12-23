# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which sentence of a skill's description moves selection? A one-sentence ablation proxy.

For each sentence of the description, the sentence is removed from the card the selector sees
and the routing questions are asked again: the model picks from the same field, with the gold
card either whole (the baseline) or one sentence short. The change in the selection rate, with
a Student-t interval of the per-query deltas, is that sentence's sensitivity.

This is the cheap proxy. It reuses the model-choice arm of :mod:`dokimi.novelty.routing`, so it
inherits that arm's caveat: it measures a model's choice from cards, not a harness. The
sentences it flags are the ones to test in the harness (``catalog trigger-probe`` on a copy of
the catalog with that sentence removed). A proxy delta is not a harness delta until a harness
run has checked it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import fmean

from dokimi.eval import stats
from dokimi.eval.stats import mean_ci
from dokimi.novelty.noise import partial_record
from dokimi.novelty.routing import Candidate, model_routing

#: The interval's level, and the bootstrap resamples of its fallback without SciPy. Fixed, so a result can be re-read.
RESAMPLES = 2000
CONFIDENCE = 0.95
#: Fewer shared queries than this and the interval is not read as significant: a few queries
#: that move alike give a narrow interval that the queries cannot back.
MIN_QUERIES_SIGNIFICANT = 5
#: Equal deltas (open ends) mean every query moved alike, which is a sign test: it rejects at 5% from 6 queries (p = 2/2**6), not at 5 (p = 2/2**5 = 0.0625).
MIN_QUERIES_ZERO_WIDTH = 6
SEED = 0

_SENTENCE_END = re.compile(r"""(?P<punctuation>[.!?])["'’”]*(?P<space> )(?=\S)""")
# A full stop after these does not end a sentence ("use X, e.g. Y. Then ...").
# Only as a whole word: "envs." still ends a sentence.
_ABBREVIATION_END = re.compile(r"""(?:^|[\s("'‘“])(?:e\.g|i\.e|etc|vs|cf)\.$""", re.I)


def split_sentences(text: str) -> list[str]:
    """The sentences of a description, in order, each kept whole.

    Whitespace runs collapse to one space. A sentence ends at ``.``, ``!`` or ``?`` followed by
    optional closing quotes and whitespace, except after a common abbreviation.
    """
    flat = " ".join(text.split())
    if not flat:
        return []
    sentences = []
    start = 0
    for boundary in _SENTENCE_END.finditer(flat):
        if _ABBREVIATION_END.search(flat[start:boundary.end("punctuation")]):
            continue
        sentences.append(flat[start:boundary.start("space")])
        start = boundary.end()
    sentences.append(flat[start:])
    return sentences


@dataclass(frozen=True)
class Ablation:
    """One sentence removed from a description: its position, its text and the card left."""

    index: int
    sentence: str
    description: str


def ablations(description: str) -> list[Ablation]:
    """The description with each sentence removed in turn; the rest keep their order.

    A one-sentence description gives one ablation whose card is the name alone: that is the
    measurement of the whole description, not of a sentence of it.
    """
    sentences = split_sentences(description)
    out: list[Ablation] = []
    for index, sentence in enumerate(sentences):
        rest = " ".join(s for i, s in enumerate(sentences) if i != index)
        out.append(Ablation(index=index, sentence=sentence, description=rest))
    return out


def arm_plan(gold: Candidate, competitors: list[Candidate]) -> list[tuple[str, list[Candidate]]]:
    """The field each arm of the run selects from: the baseline, then one arm per ablation.

    Only the gold card differs between arms; the competitors are the same in every arm, so the
    arms are paired on the query and the card-order permutation.
    """
    baseline = Candidate(name=gold.name, description=" ".join(gold.description.split()))
    arms = [("baseline", [baseline, *competitors])]
    for ablation in ablations(gold.description):
        card = Candidate(name=gold.name, description=ablation.description)
        arms.append((f"sentence {ablation.index}", [card, *competitors]))
    return arms


def _query_rates(rows: list[dict]) -> dict[str, float]:
    """Selection rate per query over replies, including abstentions."""
    tally: dict[str, list[int]] = {}
    for row in rows:
        if row.get("error"):
            continue
        slot = tally.setdefault(row["query"], [0, 0])
        slot[0] += 1 if row.get("correct") else 0
        slot[1] += 1
    return {query: hits / attempts for query, (hits, attempts) in tally.items()}


def paired_delta(baseline_rows: list[dict], ablated_rows: list[dict], *, seed: int = SEED) -> dict:
    """The change in selection rate from baseline to ablated, over the queries both arms attempted.

    Each shared query has equal weight in both arms regardless of how many repeats returned.
    The interval is the Student-t interval at :data:`CONFIDENCE` of the per-query deltas
    (:func:`dokimi.eval.stats.mean_ci`), clipped to [-1, 1]; without SciPy it is a percentile
    bootstrap of :data:`RESAMPLES` resamples from ``seed``. Queries that all move by the same
    amount would give a zero-width interval at that amount, which is no 95% range of the delta:
    ``ci_low`` and ``ci_high`` are then ``None`` (open), beside the ``delta`` (#2114).
    ``significant`` is that the interval excludes 0 before its ends are rounded to four places, on
    :data:`MIN_QUERIES_SIGNIFICANT` or more queries; when the per-query deltas are all the same, it is
    the sign test of :data:`MIN_QUERIES_ZERO_WIDTH` or more queries that all moved the same way.
    ``queries_worse`` and ``queries_better`` count the queries whose own hit rate fell or rose.
    """
    return _paired(baseline_rows, ablated_rows, seed)[0]


def _paired(baseline_rows: list[dict], ablated_rows: list[dict], seed: int) -> tuple[dict, str | None]:
    """:func:`paired_delta` and the ``method`` :func:`mean_ci` reports for its interval (None with no shared query)."""
    base, arm = _query_rates(baseline_rows), _query_rates(ablated_rows)
    shared = sorted(base.keys() & arm.keys())
    attempted = {row["query"] for rows in (baseline_rows, ablated_rows) for row in rows}
    dropped = len(attempted) - len(shared)
    if not shared:
        return ({"n_queries": 0, "n_queries_dropped": dropped, "baseline_rate": None,
                 "ablated_rate": None, "delta": None, "ci_low": None, "ci_high": None,
                 "significant": False, "queries_worse": 0, "queries_better": 0}, None)
    per_query = [arm[q] - base[q] for q in shared]
    ci = mean_ci(per_query, confidence=CONFIDENCE, seed=seed, ndigits=None, bounds=(-1.0, 1.0), n_resamples=RESAMPLES)
    low, high = ci["lo"], ci["hi"]  # unrounded: the verdict reads these, the saved ends are rounded for display
    constant = max(per_query) - min(per_query) <= 1e-9  # mutation-ok[shift-boundary]: a spread of exactly 1e-9 needs rates no hits/attempts ratio gives
    # mutation-ok[drop-clause]: mean_ci calls a sample degenerate at the same 1e-9 spread, so the second clause only guards a rounding edge of that rule
    tied = constant or ci.get("method") == "degenerate"
    floor = MIN_QUERIES_ZERO_WIDTH if tied else MIN_QUERIES_SIGNIFICANT
    paired = {
        "n_queries": len(shared),
        "n_queries_dropped": dropped,
        "baseline_rate": round(fmean(base[q] for q in shared), 4),
        "ablated_rate": round(fmean(arm[q] for q in shared), 4),
        "delta": round(fmean(per_query), 4),
        # every query moved alike: a zero-width interval there is no 95% range of the delta, so both ends are open (#2114)
        "ci_low": None if tied else round(low, 4),
        "ci_high": None if tied else round(high, 4),
        "significant": len(shared) >= floor and (low > 0 or high < 0),
        "queries_worse": sum(d < 0 for d in per_query),
        "queries_better": sum(d > 0 for d in per_query),
    }
    return paired, ci.get("method")


def _interval_method(used: set[str | None]) -> str:
    """The interval the sentences got, from the ``method`` of their :func:`mean_ci` calls.

    A bootstrap among them names the bootstrap; with none computed yet, SciPy's presence decides.
    """
    undecided = not used - {None, "degenerate"}
    if "percentile_bootstrap" in used or (undecided and not stats.HAS_SCIPY):
        return f"percentile bootstrap over queries, {RESAMPLES} resamples, clipped to [-1, 1]"
    return "Student-t interval of the per-query deltas, clipped to [-1, 1]"


def run_sensitivity(gold: Candidate, competitors: list[Candidate], queries: list[str], *,
                    client, seed: int = 0, repeats: int = 1) -> dict:
    """Run the baseline and every one-sentence ablation through the model-choice arm.

    Arms run in order and stop at a spend limit, an unpriced call, or a permanent error.
    Completed ablations are reported even if their last reply stopped the run. The result
    carries ``partial`` if any planned calls were left unmade. A baseline with no reply ends
    the run before any ablation: nothing could be paired with it.
    """
    plan = arm_plan(gold, competitors)
    calls_per_arm = len(queries) * repeats
    planned = len(plan) * calls_per_arm
    base = model_routing(plan[0][1], queries, client=client, gold=0, seed=seed, repeats=repeats)
    done_calls = base["n_calls"]
    result: dict = {
        "method": "sentence_ablation_over_model_choice",
        "model": client.model,
        "gold": gold.name,
        "n_candidates": len(plan[0][1]),
        "n_queries": len(queries),
        "n_sentences": len(plan) - 1,
        "repeats": repeats,
        "seed": seed,
        "baseline": {k: base[k] for k in ("selection_rate", "selection_rate_among_answered",
                                          "n_calls", "n_abstained", "n_failed")},
        "baseline_card": plan[0][1][0].card,
        "ci": {"level": CONFIDENCE, "method": _interval_method(set())},
        "sentences": [],
        "largest": [],
        "note": (
            "A proxy: a model picks from the same cards with one sentence of the gold card removed. "
            "It measures a model's choice from cards, not a harness. Test the largest "
            "sentences with catalog trigger-probe on a catalog copy with the sentence removed."
        ),
    }
    result["baseline"]["errors"] = _error_rows(base)
    if "cap_stop" in base:
        return _stopped(result, base, done_calls, planned)
    if base["selection_rate"] is None:
        return result
    methods: set[str | None] = set()
    for (_label, field), ablation in zip(plan[1:], ablations(gold.description), strict=True):
        arm = model_routing(field, queries, client=client, gold=0, seed=seed, repeats=repeats)
        done_calls += arm["n_calls"]
        if arm["n_calls"] == calls_per_arm:
            paired, method = _paired(base["per_query"], arm["per_query"], seed)
            methods.add(method)
            result["ci"]["method"] = _interval_method(methods)
            result["sentences"].append({
                "index": ablation.index,
                "sentence": ablation.sentence,
                "ablated_card": field[0].card,
                "selection_rate": arm["selection_rate"],
                "n_calls": arm["n_calls"],
                "n_failed": arm["n_failed"],
                "errors": _error_rows(arm),
                **paired,
            })
        if "cap_stop" in arm:
            return _stopped(result, arm, done_calls, planned)
    result["largest"] = _rank(result["sentences"])
    return result


def _error_rows(arm: dict) -> list[dict]:
    return [row for row in arm["per_query"] if row.get("error")]


def _rank(sentences: list[dict]) -> list[int]:
    """The indexes of the three sentences with the largest non-zero |delta|, ties by position."""
    ranked = [s for s in sentences if s["delta"]]
    ranked.sort(key=lambda s: (-abs(s["delta"]), s["index"]))
    return [s["index"] for s in ranked[:3]]


def _stopped(result: dict, arm: dict, calls_done: int, calls_planned: int) -> dict:
    """Rank finished ablations and mark the result partial if calls were left unmade."""
    result["largest"] = _rank(result["sentences"])
    if calls_done < calls_planned:
        result["partial"] = partial_record(arm["cap_stop"], calls_done, calls_planned, arm["stop_reason"])
    return result
