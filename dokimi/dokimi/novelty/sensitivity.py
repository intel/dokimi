# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which sentence of a skill's description moves selection? A one-sentence ablation proxy.

For each sentence of the description, the sentence is removed from the card the selector sees
and the routing questions are asked again: the model picks from the same field, with the gold
card either whole (the baseline) or one sentence short. The change in the selection rate, with
a paired bootstrap interval over the queries, is that sentence's sensitivity.

This is the cheap proxy. It reuses the model-choice arm of :mod:`dokimi.novelty.routing`, so it
inherits that arm's caveat: it measures a model's choice from cards, not a harness. The
sentences it flags are the ones to test in the harness (``catalog trigger-probe`` on a copy of
the catalog with that sentence removed). A proxy delta is not a harness delta until a harness
run has checked it.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from dokimi.novelty.routing import Candidate, model_routing
from dokimi.novelty.noise import partial_record

#: Bootstrap resamples and the interval's level. Fixed, so a result can be re-read.
RESAMPLES = 2000
CONFIDENCE = 0.95
#: Fewer shared queries than this and the interval is not read as significant: with one or two
#: queries every resample repeats the same pairs, so the interval collapses onto the point delta.
MIN_QUERIES_SIGNIFICANT = 5
SEED = 0

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")
# A full stop after these does not end a sentence ("use X, e.g. Y. Then ...").
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "cf.")


def split_sentences(text: str) -> list[str]:
    """The sentences of a description, in order, each kept whole.

    Whitespace runs collapse to one space. A sentence ends at ``.``, ``!`` or ``?`` followed by
    whitespace, except after a common abbreviation. A one-sentence description is one sentence.
    """
    flat = " ".join(text.split())
    if not flat:
        return []
    merged: list[str] = []
    for part in _SENTENCE_END.split(flat):
        if merged and merged[-1].lower().endswith(_ABBREVIATIONS):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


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


def _per_query(rows: list[dict]) -> dict[str, tuple[int, int]]:
    """Per query text: (hits, attempted calls). A failed call is not an attempt."""
    tally: dict[str, list[int]] = {}
    for row in rows:
        if row.get("error"):
            continue
        slot = tally.setdefault(row["query"], [0, 0])
        slot[0] += 1 if row.get("correct") else 0
        slot[1] += 1
    return {query: (hits, attempts) for query, (hits, attempts) in tally.items()}


def paired_delta(baseline_rows: list[dict], ablated_rows: list[dict], *, seed: int = SEED,
                 resamples: int = RESAMPLES) -> dict:
    """The change in selection rate from baseline to ablated, over the queries both arms attempted.

    The unit of resampling is the query, so the calls one query makes (its repeats) stay together.
    The interval is the percentile bootstrap at :data:`CONFIDENCE`. ``queries_worse`` and
    ``queries_better`` count the queries whose own hit rate fell or rose; they show whether a
    delta is one query moving or many.
    """
    base, arm = _per_query(baseline_rows), _per_query(ablated_rows)
    shared = sorted(q for q in base.keys() & arm.keys() if base[q][1] and arm[q][1])
    dropped = len(set(base) | set(arm)) - len(shared)
    if not shared:
        return {"n_queries": 0, "n_queries_dropped": dropped, "baseline_rate": None,
                "ablated_rate": None, "delta": None, "ci_low": None, "ci_high": None,
                "significant": False, "queries_worse": 0, "queries_better": 0}
    pairs = [(base[q], arm[q]) for q in shared]

    def delta_of(sample: list[tuple[tuple[int, int], tuple[int, int]]]) -> float:
        base_hits = sum(b[0] for b, _ in sample)
        base_calls = sum(b[1] for b, _ in sample)
        arm_hits = sum(a[0] for _, a in sample)
        arm_calls = sum(a[1] for _, a in sample)
        return arm_hits / arm_calls - base_hits / base_calls

    point = delta_of(pairs)
    rng = random.Random(seed)
    draws = sorted(delta_of([pairs[rng.randrange(len(pairs))] for _ in pairs])
                   for _ in range(resamples))
    tail = (1 - CONFIDENCE) / 2
    low = draws[int(tail * resamples)]
    high = draws[min(resamples - 1, int((1 - tail) * resamples))]
    base_rate = sum(b[0] for b, _ in pairs) / sum(b[1] for b, _ in pairs)
    arm_rate = sum(a[0] for _, a in pairs) / sum(a[1] for _, a in pairs)
    per_query = [(a[0] / a[1]) - (b[0] / b[1]) for b, a in pairs]
    return {
        "n_queries": len(shared),
        "n_queries_dropped": dropped,
        "baseline_rate": round(base_rate, 4),
        "ablated_rate": round(arm_rate, 4),
        "delta": round(point, 4),
        "ci_low": round(low, 4),
        "ci_high": round(high, 4),
        "significant": len(shared) >= MIN_QUERIES_SIGNIFICANT and (low > 0 or high < 0),
        "queries_worse": sum(d < 0 for d in per_query),
        "queries_better": sum(d > 0 for d in per_query),
    }


def run_sensitivity(gold: Candidate, competitors: list[Candidate], queries: list[str], *,
                    client, seed: int = 0, repeats: int = 1) -> dict:
    """Run the baseline and every one-sentence ablation through the model-choice arm.

    Arms run in order and stop at the first the spend cap (or an unpriced call, or a permanent
    error) cuts short: the result then carries ``partial`` with the calls made of the calls
    planned, and only the arms that finished are reported. An arm that finished is never
    re-run.
    """
    plan = arm_plan(gold, competitors)
    planned = len(plan) * len(queries) * repeats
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
        "ci": {"level": CONFIDENCE, "method": f"paired percentile bootstrap over queries, {RESAMPLES} resamples"},
        "sentences": [],
        "largest": [],
        "note": (
            "A proxy: a model picks from the same cards with one sentence of the gold card removed. "
            "It measures a model's choice from cards, not a harness. Test the largest "
            "sentences with catalog trigger-probe on a catalog copy with the sentence removed."
        ),
    }
    if "cap_stop" in base:
        return _stopped(result, base, done_calls, planned, [])  # the baseline stopped: no arm to rank
    for (_label, field), ablation in zip(plan[1:], ablations(gold.description), strict=True):
        arm = model_routing(field, queries, client=client, gold=0, seed=seed, repeats=repeats)
        done_calls += arm["n_calls"]
        if "cap_stop" in arm:
            return _stopped(result, arm, done_calls, planned, _rank(result["sentences"]))
        paired = paired_delta(base["per_query"], arm["per_query"], seed=seed)
        result["sentences"].append({
            "index": ablation.index,
            "sentence": ablation.sentence,
            "ablated_card": field[0].card,
            "selection_rate": arm["selection_rate"],
            "n_calls": arm["n_calls"],
            **paired,
        })
    result["largest"] = _rank(result["sentences"])
    return result


def _rank(sentences: list[dict]) -> list[int]:
    """The indexes of the three sentences with the largest non-zero |delta|, ties by position."""
    ranked = [s for s in sentences if s["delta"]]
    ranked.sort(key=lambda s: (-abs(s["delta"]), s["index"]))
    return [s["index"] for s in ranked[:3]]


def _stopped(result: dict, arm: dict, calls_done: int, calls_planned: int, largest: list[int]) -> dict:
    """The result of a run the spend cap stopped: the arms that finished, ranked, and the partial block."""
    result["largest"] = largest
    result["partial"] = partial_record(arm["cap_stop"], calls_done, calls_planned, arm["stop_reason"])
    return result
