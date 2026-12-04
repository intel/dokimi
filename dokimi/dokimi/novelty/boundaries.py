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
               tied_groups: list[list[str]], calls: list[tuple[str, str, str]] | None = None,
               acceptable: dict[str, dict[str, list[str]]] | None = None) -> list[dict]:
    """The boundary pairs of one arm, most crossed calls first.

    ``confusion`` is the arm's gold-to-picked counts (calls, so repeats count each time). ``calls``
    lists each scored call as ``(gold, query, picked)``; without it every pick in ``confusion`` is
    one distinct query. A pick that is an ``acceptable`` name for its query is no crossing.
    Each row has ``skills`` (the pair, in name order), ``picks`` (``"a->b"``: how many of a's
    calls went to b), ``queries`` (the same, as distinct queries: repeats of one query count once),
    ``rates`` (``picks`` over each gold's scored calls, ``None`` for a skill with none scored) and
    ``shared_terms`` (the content words both descriptions hold, sorted). A pair needs at least
    ``BOUNDARY_MIN_PICKS`` distinct queries across, and a rate of ``BOUNDARY_RATE`` or more compared
    unrounded. A tied group is reported on its own line and is left out here.
    """
    tied = {frozenset(g) for g in tied_groups}
    scored = {gold: sum(picks.values()) for gold, picks in confusion.items()}
    words = {name: set(tokenize(text)) for name, text in descriptions.items()}
    if calls is None:
        calls = [(g, f"{g}#{p}#{i}", p) for g, picks in confusion.items()
                 for p, n in picks.items() for i in range(n)]
    crossed: dict[tuple[str, str], list[str]] = {}
    for gold, query, picked in calls:
        if gold != picked and picked not in (acceptable or {}).get(gold, {}).get(query, ()):
            crossed.setdefault((gold, picked), []).append(query)
    out: list[dict] = []
    names = sorted(descriptions)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if any({a, b} <= group for group in tied):
                continue
            pairs = ((a, b), (b, a))
            n = {pair: len(crossed.get(pair, ())) for pair in pairs}
            q = {pair: len(set(crossed.get(pair, ()))) for pair in pairs}
            if sum(q.values()) < BOUNDARY_MIN_PICKS or not any(
                    scored.get(x) and n[x, y] / scored[x] >= BOUNDARY_RATE for x, y in pairs):
                continue
            rates = {f"{x}->{y}": (round(n[x, y] / scored[x], 4) if scored.get(x) else None)
                     for x, y in pairs}
            out.append({"skills": [a, b], "picks": {f"{x}->{y}": n[x, y] for x, y in pairs},
                        "queries": {f"{x}->{y}": q[x, y] for x, y in pairs}, "rates": rates,
                        "shared_terms": sorted(words[a] & words[b])})
    out.sort(key=lambda row: (-sum(row["picks"].values()), row["skills"]))
    return out


def boundary_line(arm: str, row: dict, limit: int = 8, unit: str = "queries") -> str:
    """One boundary as a report line, with the fix it suggests; ``unit`` is what the arm counts."""
    a, b = row["skills"]
    terms = row["shared_terms"]
    shown = ", ".join(terms[:limit]) + (f" (+{len(terms) - limit} more)" if len(terms) > limit else "")
    return (f"{arm}: boundary {a} / {b}: {row['picks'][f'{a}->{b}']} of {a}'s {unit} went to {b}, "
            f"{row['picks'][f'{b}->{a}']} of {b}'s to {a}; both descriptions say: {shown or '(no shared words)'}. "
            "Add a sentence to one description that says which requests are not its own, or list the "
            "other skill as `acceptable` for the queries both answer")
