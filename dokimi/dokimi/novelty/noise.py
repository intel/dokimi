# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The partial marker of a routing result cut short by ``--max-usd``, and the repeat noise
of a model arm. Split from ``routing.py``, which stays under its size cap."""

from __future__ import annotations

from collections import Counter


def partial_record(message: str, calls_done: int, calls_planned: int,
                   reason: str) -> dict:
    """The marker of a result cut short by ``--max-usd``, an unpriced call or a permanent error.

    ``reason`` is the stop reason the router gives: ``spend_cap``, ``no_price`` or ``permanent_error``.
    It says what ran, of what was planned.
    """
    return {"reason": reason, "calls_done": calls_done, "calls_planned": calls_planned,
            "message": message}


def repeat_noise(groups: list[list[dict]], repeats: int | None = None) -> dict:
    """Agreement across the repeats of each query, and the run-to-run spread of the rate.

    Always returns the same keys. ``n_repeats`` is ``repeats``, else the length of the first
    group. With one repeat the agreement and spread fields are ``None``; the rate stays in
    ``selection_rate_by_repeat``.

    A query's agreement is the share of its answered repeats that gave its most common
    pick; distinct file paths count as different picks even when the display name is the same.
    An abstention counts as a pick. ``selection_rate_by_repeat`` reads each repeat as
    its own run over the same queries, and ``half_range`` is half the gap between the
    highest and the lowest of those rates. It is a crude sampling noise floor: a few repeats
    estimate it coarsely, and it says nothing about a change of cards or queries. The
    per-repeat rates cover only the queries with no failed call in any repeat
    (``n_queries_compared``), so a transient error does not read as noise.

    Args:
        groups: One list per query, holding that query's rows in repeat order.
        repeats: The repeat count the run asked for; ``None`` reads it from ``groups``.
    """
    if repeats is None:
        repeats = len(groups[0]) if groups else 0
    per_query: list[dict] = []
    for group in groups:
        answered = [row for row in group if not row.get("error")]
        labels = ["(abstained)" if row.get("abstained") else row["picked"] for row in answered]
        identities = [
            (None, None) if row.get("abstained") else (row.get("picked_path"), row["picked"])
            for row in answered
        ]
        modal, modal_path, agreement = None, None, None
        if identities:
            identity, count = Counter(identities).most_common(1)[0]
            modal = labels[identities.index(identity)]
            modal_path = identity[0]
            if repeats > 1:  # one repeat agrees with itself by construction: nothing to measure
                agreement = round(count / len(identities), 4)
        per_query.append({
            "query": group[0]["query"],
            "modal_pick": modal,
            "modal_pick_path": modal_path,
            "agreement": agreement,
            "picks": labels,
            "picked_paths": [path for path, _ in identities],
            "n_correct": sum(1 for row in group if row.get("correct")),
        })
    rates: list[float | None] = []
    # Every repeat's rate covers the same queries (no failed call in any repeat): a per-repeat
    # denominator would report a transient provider error as sampling noise.
    complete = [group for group in groups if not any(row.get("error") for row in group)]
    for repeat in range(repeats):
        rates.append(round(sum(1 for g in complete if g[repeat].get("correct")) / len(complete), 4)
                     if complete else None)
    known = [rate for rate in rates if rate is not None]
    agreements = [row["agreement"] for row in per_query if row["agreement"] is not None]
    return {
        "n_repeats": repeats,
        "mean_agreement": round(sum(agreements) / len(agreements), 4) if agreements else None,
        # None, not 0, with one repeat: a count of 0 would read as a stable selector.
        "unstable_queries": sum(1 for a in agreements if a < 1) if repeats > 1 else None,
        "selection_rate_by_repeat": rates,
        "n_queries_compared": len(complete),
        "half_range": round((max(known) - min(known)) / 2, 4) if len(known) > 1 else None,
        "per_query": per_query,
    }
