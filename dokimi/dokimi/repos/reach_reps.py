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
from pathlib import Path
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


def merged_row(rows: list[dict[str, Any]], first: int | None = None) -> dict[str, Any]:
    """One scenario row from its reps' rows: the cost summed, the first usable rep's answer fields, the tokens and
    unknown tokens of every rep, the largest prose count, and an error only when every rep errored. Each rep's own
    row is kept under ``reps``. The prose count and the shadow vote come from the ``first`` reps only (the others are
    --confirm-surprises runs, which re-vote only the surprising cells)."""
    if len(rows) == 1:
        return rows[0]
    initial = rows[:first] if first else rows
    usable = [r for r in rows if not r["error"]]
    base = dict(usable[0] if usable else rows[0])
    costs = [r["cost_usd"] for r in rows if r.get("cost_usd") is not None]
    proses = [r["prose"] for r in initial if not r["error"] and r.get("prose") is not None]
    base.update(
        cost_usd=round(sum(costs), 6) if costs else None,
        reported=sorted({t for r in rows for t in r.get("reported", [])}),
        unknown=sorted({t for r in rows for t in r.get("unknown", [])}),
        prose=max(proses) if proses else base.get("prose"),
        error=None if usable else rows[0]["error"],
        reps=[{k: v for k, v in r.items() if k != "shadow"} for r in rows],
    )
    shadows = [r["shadow"] for r in initial if r.get("shadow")]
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


def dry_run_plan(files: list[str], runs: list[dict[str, Any]], reps: int, confirm: bool) -> dict[str, Any]:
    """The --dry-run payload: each planned run is made ``reps`` times, and --confirm-surprises may add CONFIRM_REPS
    to any scenario."""
    return {"files": files, "runs": runs, "reps": reps, "calls": len(runs) * reps,
            **({"confirm_surprises": CONFIRM_REPS, "max_calls": len(runs) * (reps + CONFIRM_REPS)} if confirm else {})}


def file_sizes(workspace: Path, paths: list[str]) -> dict[str, int]:
    """The size in bytes of each seeded file of ``paths`` (in ``workspace``), for the profile's size limit."""
    return {p: (workspace / p).stat().st_size for p in paths}


def _dir(path: str) -> str:
    """The directory a guidance file applies to: its own, or for Claude Code project memory in a ``.claude`` folder
    (``.claude/CLAUDE.md``, ``sub/.claude/CLAUDE.md``) the folder that holds it."""
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    if path.rsplit("/", 1)[-1] != "CLAUDE.md":
        return parent
    return "" if parent == ".claude" else parent.removesuffix("/.claude")


def _covers(directory: str, start: str) -> bool:
    """``directory`` is ``start`` or one of its ancestors (``""`` is the root)."""
    return directory == "" or start == directory or start.startswith(directory + "/")


def surprises(records: list[dict[str, Any]], plan: list[Any], names: tuple[str, ...],
              imported: dict[str, set[str]], aliases: dict[str, tuple[str, ...]] | None = None,
              sizes: dict[str, int] | None = None, limit: int | None = None) -> set[tuple[str, str]]:
    """(file, scenario) cells whose class contradicts an ancestors-of-cwd profile: a ``truncated`` cell (unless the
    profile declares a size ``limit`` that the files loaded or truncated in that scenario exceed together: the chain was cut), or a
    guidance file that ``loaded`` although none of its paths (the file and its ``aliases``) named like the harness's
    own guidance lies in the cwd, an ancestor of it, or on the path to the file the scenario read, and the harness did
    not reach it as an import there (``imported``, by scenario: ImportGraph.walk)."""
    by_id = {s.id: s for s in plan}
    aliases = aliases or {}
    auto: dict[str, set[str]] = {}
    for r in records:
        if r["class"] in ("loaded", "truncated"):
            auto.setdefault(r["scenario"], set()).add(r["file"])
    out: set[tuple[str, str]] = set()
    for r in records:
        scenario = by_id.get(r["scenario"])
        if scenario is None:
            continue
        if r["class"] == "truncated":
            # the limit cuts the chain the harness loads by itself: a tool read (fetched) is not part of it
            total = sum((sizes or {}).get(f, 0) for f in auto.get(r["scenario"], ()))
            if limit is None or total <= limit:
                out.add((r["file"], r["scenario"]))
            continue
        routes = [p for p in (r["file"], *aliases.get(r["file"], ())) if p.rsplit("/", 1)[-1] in names]
        if r["class"] != "loaded" or not routes:
            continue
        read_dir = _dir(scenario.read) if scenario.read else None
        expected = any(_covers(_dir(p), scenario.cwd) or (read_dir is not None and _covers(_dir(p), read_dir))
                       for p in routes)
        if not (expected or r["file"] in imported.get(r["scenario"], ())):
            out.add((r["file"], r["scenario"]))
    return out
