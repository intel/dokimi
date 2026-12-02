# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Boundary findings of an all-vs-all routing run: two skills whose descriptions overlap.

When one skill takes a large share of another's queries, the misses are often not the router's
fault: both descriptions claim the same ground. A boundary names the pair, how many queries
went each way, and the content words both descriptions use, so the fix is a boundary sentence
in one description or ``acceptable`` alternatives for the shared queries, not a retry.
"""

from __future__ import annotations

from .routing import tokenize

#: A pair is a boundary when either skill took at least this share of the other's scored queries.
BOUNDARY_RATE = 0.25
#: ...and at least this many queries in all crossed between them, so one stray pick is not a finding.
BOUNDARY_MIN_PICKS = 2


def boundaries(confusion: dict[str, dict[str, int]], descriptions: dict[str, str],
               tied_groups: list[list[str]]) -> list[dict]:
    """The boundary pairs of one arm, most crossed queries first.

    ``confusion`` is the arm's gold-to-picked counts. Each row has ``skills`` (the pair, in name
    order), ``picks`` (``"a->b"``: how many of a's queries went to b), ``rates`` (the same over
    each gold's scored queries, ``None`` for a skill with none scored) and ``shared_terms`` (the
    content words both descriptions hold, sorted). A tied group is reported on its own line and is
    left out here.
    """
    tied = {frozenset(g) for g in tied_groups}
    scored = {gold: sum(picks.values()) for gold, picks in confusion.items()}
    words = {name: set(tokenize(text)) for name, text in descriptions.items()}
    out: list[dict] = []
    names = sorted(descriptions)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if any({a, b} <= group for group in tied):
                continue
            ab = confusion.get(a, {}).get(b, 0)
            ba = confusion.get(b, {}).get(a, 0)
            rates = {f"{x}->{y}": (round(n / scored[x], 4) if scored.get(x) else None)
                     for x, y, n in ((a, b, ab), (b, a, ba))}
            if ab + ba < BOUNDARY_MIN_PICKS or not any(r is not None and r >= BOUNDARY_RATE
                                                       for r in rates.values()):
                continue
            out.append({"skills": [a, b], "picks": {f"{a}->{b}": ab, f"{b}->{a}": ba}, "rates": rates,
                        "shared_terms": sorted(words[a] & words[b])})
    out.sort(key=lambda row: (-sum(row["picks"].values()), row["skills"]))
    return out


def boundary_line(arm: str, row: dict, limit: int = 8) -> str:
    """One boundary as a report line, with the fix it suggests."""
    a, b = row["skills"]
    terms = row["shared_terms"]
    shown = ", ".join(terms[:limit]) + (f" (+{len(terms) - limit} more)" if len(terms) > limit else "")
    return (f"{arm}: boundary {a} / {b}: {row['picks'][f'{a}->{b}']} of {a}'s queries went to {b}, "
            f"{row['picks'][f'{b}->{a}']} of {b}'s to {a}; both descriptions say: {shown or '(no shared words)'}. "
            "Add a sentence to one description that says which requests are not its own, or list the "
            "other skill as `acceptable` for the queries both answer")
