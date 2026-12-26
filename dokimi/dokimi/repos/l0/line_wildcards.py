# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A wildcard claim (``time_*``) whose line names a file of the tree: the match is looked up in that file first (contract §8, #2136)."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from .identifier_claims import _is_wildcard_name, wildcard_matches, word_place
from .own_files import code_files, comment_words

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
    """Where ``pattern`` matches: in the code of a file of ``named``, else in its comments, else in the tree and in none of them; ``None`` when no word matches or no file of ``named`` was read."""
    words = scan.corpus()
    coded = scan.cached("coded_files", lambda: {f for held in words.holders.values() for f in held})
    held = {name: files for name in dict.fromkeys(named) if (files := {f for f in _files(scan, name) if f in coded or _commented(scan, f)})}
    matches = sorted(wildcard_matches(pattern, words.every))
    if not held or not matches:
        return None
    files = set().union(*held.values())
    for word in matches:
        if path := next((f for f in words.holders.get(word, ()) if f in files), None):
            return f"`{pattern}` matches `{word}` in {path}"
    noted: dict[str, str] = {}
    for path in sorted(files):
        for word, line in _commented(scan, path).items():
            noted.setdefault(word, f"{path}:{line}")
    for word in matches:
        if word in noted:
            return f"`{pattern}` matches `{word}` in a comment, {noted[word]}"
    return f"`{pattern}` matches `{matches[0]}` in {word_place(words, matches[0])}, not in {', '.join(list(held)[:3])}, which the line names"


def _commented(scan: Scan, path: str) -> dict[str, int]:
    """:func:`comment_words` of ``path``, read once per scan; none for a file the identifier check does not read.

    The corpus keeps one comment per word, and none for a word some code has, so a named file is asked itself."""
    cache: dict[str, dict[str, int]] = scan.cached("comment_words", dict)
    if path not in cache:
        read = scan.cached("corpus_files", lambda: set(code_files(scan.files, scan.guidance, scan.manifest_paths)))
        cache[path] = comment_words(path, scan.text(path)) if path in read else {}
    return cache[path]


def _files(scan: Scan, path: str) -> set[str]:
    """The tracked file ``path`` names, or the files under the directory it names, through a link to a directory too."""
    folder = scan._dir_of(path)
    if folder is None:
        return {scan._through_link(path) or path}
    return {f for f in scan.files if folder == "." or f.startswith(f"{folder}/")}
