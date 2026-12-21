# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The files the scan does not read that ``scan.toml`` acknowledges, and the claims a listed doc would give (#1753).

An ``[[unscanned]]`` entry names a doc of ``referenced_unscanned`` or an instruction file of the ``instruction file
not scanned`` warning that the repository leaves out on purpose, with a reason. The file stays in the report with that
reason, and leaves the console notice, the ``referenced-unscanned`` finding and the warning. Each listed doc carries
the counts it would give as an ``also_scan`` doc, which no total, verdict or exit code reads.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from typing import Any

from .config import ScanConfig, Unscanned, apply_config, load_config
from .core import Scan

SETTINGS_KEY = "scan_config"  # the key of the settings in the scan's cache: read once per scan

Counter = Callable[[list[dict[str, Any]]], dict[str, int]]


def settings_of(scan: Scan) -> ScanConfig:
    """The ``scan.toml`` settings of the scan's tree, as :func:`dokimi.repos.l0.scan_repo` applies them."""
    config: ScanConfig = scan.cached(SETTINGS_KEY, lambda: load_config(scan.tree))
    return config


def acknowledging(entries: Iterable[Unscanned], path: str) -> Unscanned | None:
    """The first entry whose ``path`` matches ``path``: a file counts for one entry, as a claim does for one [[ignore]] entry."""
    return next((entry for entry in entries if entry.matches(path)), None)


def described(listed: list[dict[str, Any]], scan: Scan, count: Counter) -> list[dict[str, Any]]:
    """``listed``, the ``referenced_unscanned`` entries, each with the ``counts`` its doc gives (absent when it cannot be
    read) and ``acknowledged``, the reason of the ``[[unscanned]]`` entry that matches it (absent when none does)."""
    config = settings_of(scan)
    for item in listed:
        counts = doc_counts(scan, item["file"], config, count)
        if counts is not None:
            item["counts"] = counts
        if entry := acknowledging(config.unscanned, item["file"]):
            item["acknowledged"] = entry.reason
    return listed


def doc_counts(scan: Scan, doc: str, config: ScanConfig, count: Counter) -> dict[str, int] | None:
    """The counts ``doc`` gives when scanned as an ``also_scan`` doc is, with the same settings; None when it cannot be
    read. It is checked on a copy of ``scan``, so the scan's claims and the files it could not read stay as they are."""
    probe = copy.copy(scan)
    probe.claims = []
    probe.unread = dict(scan.unread)
    skipped: dict[str, str] = {}
    probe.preload([doc], skipped)
    if skipped:
        return None
    probe.check_file(doc)
    claims = [dict(c.to_dict(), source="framework") for c in probe.claims]
    apply_config(claims, config, scan.files, scan.is_file)
    return count(claims)


def acknowledged_block(entries: tuple[Unscanned, ...], files: Iterable[str]) -> list[dict[str, Any]]:
    """``scan_config.unscanned``: each entry with its ``path``, ``reason``, ``line`` and the ``files`` (listed docs and
    unscanned instruction files, in that order) it ``matched``; an entry an earlier one leaves nothing to matches none."""
    matched: list[list[str]] = [[] for _ in entries]
    for f in dict.fromkeys(files):  # a file both lists name counts once
        if (entry := acknowledging(entries, f)) is not None:
            matched[entries.index(entry)].append(f)
    # mutation-ok[flip-bool]: the list is built with the length of entries, so strict=True never differs
    return [{"path": e.path, "reason": e.reason, "line": e.line, "matched": m} for e, m in zip(entries, matched, strict=True)]
