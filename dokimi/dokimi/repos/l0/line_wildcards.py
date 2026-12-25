# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A wildcard claim (``time_*``) whose line names a file of the tree: the match is looked up in that file first (contract §8, #2136)."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from .identifier_claims import _is_wildcard_name, wildcard_matches, word_place

if TYPE_CHECKING:
    from .core import Scan


def name_files(scan: Scan, file: str) -> None:
    """Give each ``ok`` wildcard claim of ``file``, the last file checked, the reason :func:`_reason` finds in the files its line names.

    A path span may follow the pattern on its line, so this runs once every span has its claim; no status and no order changes."""
    claims = list(itertools.takewhile(lambda c: c.file == file, reversed(scan.claims)))
    named: dict[int, list[str]] = {}
    for claim in reversed(claims):
        if claim.kind == "path" and claim.match:  # only a claim that resolved has a match
            named.setdefault(claim.line, []).append(claim.match)
    for claim in claims:
        if claim.kind == "identifier" and claim.status == "ok" and claim.line in named and "::" not in claim.claim and _is_wildcard_name(claim.claim):
            claim.why = _reason(scan, claim.claim, named[claim.line]) or claim.why


def _reason(scan: Scan, pattern: str, named: list[str]) -> str | None:
    """Where ``pattern`` matches: in a file of ``named``, else in the tree and in none of them; ``None`` when no word matches or no file of ``named`` was read."""
    words = scan.corpus()
    held = {name: files for name in dict.fromkeys(named) if (files := _files(scan, name) & _read(scan))}
    matches = sorted(wildcard_matches(pattern, words.every))
    if not held or not matches:
        return None
    files = set().union(*held.values())
    for word in matches:
        if place := word_place(words, word, files):
            return f"`{pattern}` matches `{word}` in {place}"
    return f"`{pattern}` matches `{matches[0]}` in {word_place(words, matches[0])}, not in {', '.join(list(held)[:3])}, which the line names"


def _read(scan: Scan) -> set[str]:
    """The files the identifier check read a word of: a doc, a guidance file and one that was not read are none of them."""
    words = scan.corpus()
    return scan.cached("read_files", lambda: {f for held in words.holders.values() for f in held} | {path for path, _ in words.in_comment.values()})


def _files(scan: Scan, path: str) -> set[str]:
    """The tracked file ``path`` names, or the files under the directory it names, through a link to a directory too."""
    folder = scan._dir_of(path)
    if folder is None:
        return {scan._through_link(path) or path}
    return {f for f in scan.files if folder == "." or f.startswith(f"{folder}/")}
