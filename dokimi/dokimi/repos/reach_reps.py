# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo reach --reps N``: each scenario runs N times and a cell's class is the majority of its reps.

One cheap-model answer per cell carries copy errors and chatty answers, so one call cannot tell noise from behaviour.
With N reps a record keeps every rep's class (``reps``) and ``agreement``, the share of usable reps that gave the
voted class. An errored rep says nothing about loading, so it does not vote; a cell whose every rep errored is
``error``. A tie goes to the class seen first among the tied ones, and its agreement (0.5 for 1-1) shows the split.
With N = 1 nothing here changes the payload.
"""

from __future__ import annotations

from collections import Counter
from typing import Any


def vote(classes: list[str]) -> tuple[str, float]:
    """The majority class of one cell's reps and the share of usable reps that gave it."""
    usable = [c for c in classes if c != "error"]
    if not usable:
        return "error", 0.0
    counts = Counter(usable)
    top = max(counts.values())
    winner = next(c for c in usable if counts[c] == top)
    return winner, round(top / len(usable), 4)


def voted(per_rep: list[dict[str, Any]]) -> dict[str, Any]:
    """One cell's classification from its reps' (``classify`` results): the first rep of the voted class gives head,
    tail and read_by_tool; ``reps`` and ``agreement`` are added only when there is more than one rep."""
    if len(per_rep) == 1:
        return per_rep[0]
    classes = [r["class"] for r in per_rep]
    cls, agreement = vote(classes)
    first = next(r for r in per_rep if r["class"] == cls)
    return {**first, "reps": classes, "agreement": agreement}


def merged_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One scenario row from its reps' rows: the cost summed, the first usable rep's answer fields, the tokens and
    unknown tokens of every rep, the largest prose count, and an error only when every rep errored. Each rep's own
    row is kept under ``reps``."""
    if len(rows) == 1:
        return rows[0]
    usable = [r for r in rows if not r["error"]]
    base = dict(usable[0] if usable else rows[0])
    costs = [r["cost_usd"] for r in rows if r.get("cost_usd") is not None]
    proses = [r["prose"] for r in usable if r.get("prose") is not None]
    base.update(
        cost_usd=round(sum(costs), 6) if costs else None,
        reported=sorted({t for r in rows for t in r.get("reported", [])}),
        unknown=sorted({t for r in rows for t in r.get("unknown", [])}),
        prose=max(proses) if proses else base.get("prose"),
        error=None if usable else rows[0]["error"],
        reps=[{k: v for k, v in r.items() if k != "shadow"} for r in rows],
    )
    shadows = [r["shadow"] for r in rows if r.get("shadow")]
    if shadows:
        base["shadow"] = {**voted([{k: s[k] for k in ("head", "tail", "read_by_tool", "class")} for s in shadows]),
                          "path": shadows[0]["path"], "tokens": shadows[0]["tokens"]}
    return base


# --confirm-surprises: the profile resolutions whose start-up rule is "the guidance of the cwd and its ancestors"
ANCESTOR_RESOLUTIONS = ("ancestors-of-cwd", "git-root-to-cwd")
CONFIRM_REPS = 2  # extra runs of a scenario that holds a surprising cell


def checks_surprises(guidance: dict[str, Any]) -> bool:
    """Whether ``--confirm-surprises`` can judge this profile: its declared resolution starts from the cwd's ancestors."""
    resolution = str(guidance.get("resolution") or "")
    return any(r in resolution for r in ANCESTOR_RESOLUTIONS)


def _dir(path: str) -> str:
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    return "" if parent == ".claude" else parent  # .claude/CLAUDE.md is project memory at the root


def _covers(directory: str, start: str) -> bool:
    """``directory`` is ``start`` or one of its ancestors (``""`` is the root)."""
    return directory == "" or start == directory or start.startswith(directory + "/")


def surprises(records: list[dict[str, Any]], plan: list[Any], names: tuple[str, ...],
              edges: dict[str, set[str]]) -> set[tuple[str, str]]:
    """(file, scenario) cells whose class contradicts an ancestors-of-cwd profile: a ``truncated`` cell (the profile
    declares no size limit), or a guidance file named like the harness's own that ``loaded`` although its directory
    is neither the cwd, an ancestor of it, nor on the path to the file the scenario read, and no file seen in that
    scenario ``@``-imports it."""
    by_id = {s.id: s for s in plan}
    seen: dict[str, set[str]] = {}
    for r in records:
        if r["class"] in ("loaded", "truncated", "fetched"):
            seen.setdefault(r["scenario"], set()).add(r["file"])
    out: set[tuple[str, str]] = set()
    for r in records:
        scenario = by_id.get(r["scenario"])
        if scenario is None:
            continue
        if r["class"] == "truncated":
            out.add((r["file"], r["scenario"]))
            continue
        if r["class"] != "loaded" or r["file"].rsplit("/", 1)[-1] not in names:
            continue
        d = _dir(r["file"])
        read_dir = _dir(scenario.read) if scenario.read else None
        imported = any(r["file"] in edges.get(f, ()) for f in seen.get(r["scenario"], ()))
        if not (_covers(d, scenario.cwd) or (read_dir is not None and _covers(d, read_dir)) or imported):
            out.add((r["file"], r["scenario"]))
    return out
