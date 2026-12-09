# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo reach` findings: each probed cell set against the loading rules the harness profile declares.

The expected state of a cell is the receipt's (``repo budget``'s start-up rules: displacement, ancestors, lazy
loading, imports); the observed state is the probe's class. A cell becomes a finding when the rules say something
about it:

- ``as_declared``: loaded where the rules expect it, or not loaded where the rules turn it off;
- ``missing``: expected and not loaded;
- ``unexpected``: loaded where the rules turn it off or do not expect it.

A cell whose expected state is unknown (a profile without Claude Code's rules, a link, an import) or whose class
is not ``loaded`` or ``not_loaded`` (an error, a truncated or fetched cell, a class this module does not know) is
no finding, nor is a ``not_loaded`` cell of a scenario that answered in prose (it may under-report, as the matrix
warns). Known patterns carry a fix hint; the ``@`` import hint only for a harness that follows imports.
"""

from __future__ import annotations

import posixpath
import re
from typing import Any

from dokimi.repos.budget import CLAUDE_ROOT, _imports, _is_resolvable, budget, imported_by
from dokimi.repos.reach import PROSE_LIMIT
from dokimi.repos.receipt import build_receipt
from dokimi.repos.source import RepoTree

KINDS = ("as_declared", "missing", "unexpected")
_TITLE = {"as_declared": "as declared", "missing": "expected but missing", "unexpected": "unexpected"}
_MENTION = re.compile(r"(?<![\w@/.])AGENTS\.md\b")


def reach_findings(payload: dict[str, Any], tree: RepoTree, profile) -> list[dict[str, Any]]:
    """The findings of a reach payload, one per file and kind, with the scenarios they were seen in."""
    chain = budget(tree, profile.guidance_names, profile.import_max_depth, profile.reads_claude_rules,
                   claude_displaces_agents=profile.claude_displaces_agents, follow_imports=profile.follows_imports)
    when_of = {e["path"]: e["when"] for e in chain["entries"]}
    receipt = build_receipt(payload, chain, tree)
    via_unprobed = _via_unprobed(tree, profile, payload)
    # a scenario that answered in prose may under-report: its not_loaded cells are no observation (conformance.cells_of)
    prose = {s["id"] for s in payload["scenarios"] if (s.get("prose") or 0) > PROSE_LIMIT}
    confirmed_prose = _confirmed_prose(payload)
    grouped: dict[tuple[str, str], list[str]] = {}
    for run in receipt["receipts"]:
        scenario = run["run_id"].removeprefix(f"{payload['salt']}:")
        for source in run["sources"]:
            if source.get("alias_of"):  # a link's cell is its target's
                continue
            if source["observed"] == "not_loaded" and (scenario in prose or (source["path"], scenario) in confirmed_prose):
                continue
            kind = _kind(source["expected"], source["observed"], when_of.get(source["path"]))
            if kind == "missing" and source["path"] in via_unprobed:
                continue  # expected only through an import the probe workspace does not hold: no verdict
            if kind:
                grouped.setdefault((source["path"], kind), []).append(scenario)
    out = []
    for (path, kind), seen in sorted(grouped.items(), key=_order):
        finding = {"kind": kind, "file": path, "scenarios": seen, "when": when_of.get(path, "unknown")}
        hint = _hint(tree, path, kind, finding["when"], payload["harness"], profile.follows_imports)
        if hint:
            finding["hint"] = hint
        out.append(finding)
    return out


def _confirmed_prose(payload: dict[str, Any]) -> set[tuple[str, str]]:
    """The confirmed cells (--confirm-surprises) of scenarios where a confirmation run answered in prose: their vote
    takes those runs, so their not_loaded is no observation either. The scenario's own prose counts the first runs."""
    first = payload.get("reps") or 1
    chatty = {s["id"] for s in payload["scenarios"]
              if any((r.get("prose") or 0) > PROSE_LIMIT for r in (s.get("reps") or [])[first:] if isinstance(r, dict))}
    return {(r["file"], r["scenario"]) for r in payload["records"] if r.get("confirmed") and r["scenario"] in chatty}


def _via_unprobed(tree: RepoTree, profile, payload: dict[str, Any]) -> set[str]:
    """Probed files that budget reaches only by @import chains through a file the probe workspace leaves out
    (the workspace holds guidance files, so a plain imported file is absent and the harness cannot follow the route).
    A file one chain reaches through probed files alone is not one: that route is there to load it."""
    probed = {f["path"] for f in payload["files"]}
    by = imported_by(tree, sorted(probed), profile.guidance_names, profile.import_max_depth, profile.reads_claude_rules,
                     claude_displaces_agents=profile.claude_displaces_agents, follow_imports=profile.follows_imports)
    return {path for path, roots in by.items() if not any(_probed_route(tree, profile, r, path, probed) for r in roots)}


def _probed_route(tree: RepoTree, profile, root: str, path: str, probed: set[str]) -> bool:
    """Whether ``root``'s @import chain reaches ``path`` through probed files only, within the profile's hop limit."""
    level, seen, hops = [root], {root}, 0
    while level and (profile.import_max_depth is None or hops < profile.import_max_depth):
        nxt = []
        for f in level:
            for g in sorted(_imports(tree, [f], 1, profile.reads_claude_rules)[0]):  # f's own imports
                if g == path:
                    return True
                if g in probed and g not in seen:
                    seen.add(g)
                    nxt.append(g)
        level, hops = nxt, hops + 1
    return False


def _order(item: tuple[tuple[str, str], list[str]]) -> tuple[int, str]:
    (path, kind), _ = item
    return KINDS.index(kind), path


def _kind(expected: Any, observed: str, when: str | None) -> str | None:
    if not isinstance(expected, bool) or observed not in ("loaded", "not_loaded"):
        return None
    loaded = observed == "loaded"
    if expected:
        return "as_declared" if loaded else "missing"
    if loaded:
        return "unexpected"
    return "as_declared" if when == "off" else None  # a lazy file outside its subtree is no news


def _displacers(tree: RepoTree, path: str) -> list[str]:
    """The CLAUDE* files that turn ``path`` (an AGENTS.md) off: its own directory's, else the root's."""
    own = [p for c in CLAUDE_ROOT if _is_resolvable(tree, p := posixpath.join(posixpath.dirname(path), c))]
    return own or [c for c in CLAUDE_ROOT if _is_resolvable(tree, c)]


def _hint(tree: RepoTree, path: str, kind: str, when: str, harness: dict[str, Any], imports: bool) -> str | None:
    if when != "off":  # budget turns off only an AGENTS.md
        return None
    displacers = _displacers(tree, path)
    if not displacers:
        return None
    by = displacers[0]
    if kind == "unexpected":
        return (f"{harness['name']} {harness['version']} loaded it although {by} should turn it off: "
                "the profile's displacement rule may not hold for this version")
    if not imports:  # the harness follows no @ import, so adding one cannot load the file
        return None
    rel = posixpath.relpath(path, posixpath.dirname(by) or ".")
    try:
        text = tree.read_text(by)
    except (OSError, UnicodeDecodeError, ValueError):
        text = ""
    if _MENTION.search(text):
        return f"{by} mentions AGENTS.md but does not import it: add `@{rel}` to {by}"
    return f"{by} turns it off: add `@{rel}` to {by} to load it"


def format_findings(findings: list[dict[str, Any]]) -> list[str]:
    """The text lines of the findings, under a ``Findings`` heading; none when there is nothing to say."""
    if not findings:
        return []
    lines = ["Findings (against the harness profile's declared loading rules):"]
    for f in findings:
        lines.append(f"  {_TITLE.get(f['kind'], f['kind'])}: {f['file']} in {', '.join(f['scenarios'])}")
        if f.get("hint"):
            lines.append(f"    fix: {f['hint']}")
    return lines
