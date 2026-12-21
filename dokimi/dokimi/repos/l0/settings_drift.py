# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The scan settings of a baseline report against the head's: ``demoted`` and ``settings_changed`` of the ``baseline``
block (#2108). It imports nothing of :mod:`.config`, which passes in what it needs, so the two form no cycle."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Hashable
from typing import Any

Settler = Callable[[dict[str, Any], bool, str, set[str]], tuple[str, str] | None]


def settings_drift(payload: dict[str, Any], baseline: dict[str, Any], left: Counter, key: Callable[[dict[str, Any]], Hashable],
                   ignore: Callable[[str, str, Any], Any], settler: Settler, settings: tuple[str, ...]) -> dict[str, Any]:
    """``fixed`` less ``demoted``, ``demoted`` and ``settings_changed`` of the ``baseline`` block, from the ``scan_config`` blocks of both reports.

    ``demoted`` counts the baseline's failures not failed now (``left``) that still resolve nowhere, a claim counting only for
    the baseline claim of its own place among those of its key: ``unresolved_identifier``,
    or ``unresolved_ignored`` by an ``[[ignore]]`` entry or a setting the baseline lacked. A change that can only demote or
    settle a claim the baseline's settings fail adds one warning to the report. A baseline with no ``scan_config`` adds nothing.
    ``key`` is a claim's identity, ``ignore`` builds an ``[[ignore]]`` entry, ``settler`` names the setting of those on that
    settles a claim, and ``settings`` are the settings that settle one (:mod:`.config`)."""
    old, new = baseline.get("scan_config"), payload.get("scan_config")
    if not isinstance(old, dict) or not isinstance(new, dict):
        return {}
    changed, weaker = _settings_changed(old, new, settings)
    entries = [ignore(str(e.get("pattern")), "", e.get("kind")) for e in new.get("ignore") or [] if isinstance(e, dict)]
    on, had = {s for s in settings if new.get(s) == "ignore"}, _entries(old)
    failed: dict[Hashable, list[bool]] = {}  # per key, whether the baseline's claim at each place failed
    for c in baseline.get("claims") or []:
        failed.setdefault(key(c), []).append(str(c.get("status", "")).startswith("fail"))
    demoted: Counter = Counter()
    seen: Counter = Counter()
    for claim in payload["claims"]:
        k = key(claim)
        seen[k] += 1
        own = failed.get(k, [])
        if demoted[k] < left[k] and seen[k] <= len(own) and own[seen[k] - 1] and _held_weaker(claim, entries, had, on, old, settler):
            demoted[k] += 1
    if weaker:
        payload.setdefault("warnings", []).append(
            f"scan settings weaker than at the baseline: {'; '.join(weaker)}; a claim they demote or settle does not "
            "fail, and a baseline failure they hold counts as demoted, not fixed")
    return {"fixed": sum(left.values()) - sum(demoted.values()), "demoted": sum(demoted.values()), "settings_changed": changed}


def _entries(block: dict[str, Any]) -> set[tuple[str, Any]]:
    return {(str(e.get("pattern")), e.get("kind")) for e in block.get("ignore") or [] if isinstance(e, dict)}


def _settings_changed(old: dict[str, Any], new: dict[str, Any], settings: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """What changed from the baseline's settings ``old`` to ``new``, and the part of it that makes them weaker."""
    changed: list[tuple[str, bool]] = []
    was, now = old.get("source"), new.get("source")
    if was != now:
        changed.append((f"{was} removed" if now is None else f"{now} added" if was is None else f"settings file {was} -> {now}",
                        now is None))
    for key in ("identifiers", *settings):
        a, b = old.get(key, "unresolved"), new.get(key, "unresolved")
        if a != b:
            changed.append((f"{key} {a} -> {b}", b == ("unresolved" if key == "identifiers" else "ignore")))
    before, after = _entries(old), _entries(new)
    for verb, entries, weak in (("added", after - before, True), ("removed", before - after, False)):
        changed += [(f"[[ignore]] {verb}: `{p}`" + (f" (kind {k})" if k is not None else ""), weak)
                    for p, k in sorted(entries, key=str)]
    return [text for text, _ in changed], [text for text, weak in changed if weak]


def _held_weaker(claim: dict[str, Any], entries: list[Any], had: set[tuple[str, Any]], on: set[str],
                 old: dict[str, Any], settler: Settler) -> bool:
    """Whether ``claim`` resolves nowhere and passes only by the head's settings: ``unresolved_identifier``, or
    ``unresolved_ignored`` by the first ``[[ignore]]`` entry that matches it when the baseline lacked that entry, else
    by a setting the baseline had off."""
    status = claim.get("status")
    if status != "unresolved_ignored":
        return status == "unresolved_identifier"
    rule = next((e for e in entries if e.matches(claim)), None)
    if rule is not None:
        return (rule.pattern, rule.kind) not in had
    by = settler(claim, claim.get("source", "framework") == "framework", "unresolved", on)
    return by is not None and old.get(by[0]) != "ignore"
