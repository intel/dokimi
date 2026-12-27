# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""dokimi's own files in a scanned tree: no evidence that a name exists in the code (contract §8)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ...artifacts import SCHEMA_VERSIONS
from . import comments, namespaces
from .doc_files import is_doc


def lexical(path: str) -> str:
    """``path`` without empty and ``.`` components (``./a//b`` is ``a/b``); ``..`` stays, since a link may make it matter."""
    return "/".join(part for part in path.split("/") if part not in ("", "."))


def is_own_file(path: str, manifest_paths: frozenset[str]) -> bool:
    """``.dokimi/`` (``scan.toml``, a committed baseline), ``.github/dokimi/scan.toml`` alone and the files the manifest
    was read from, as :func:`lexical` spells them."""
    return path.startswith(".dokimi/") or path == ".github/dokimi/scan.toml" or path in manifest_paths


def code_files(files: Iterable[str], guidance: Iterable[str], manifest_paths: Iterable[str]) -> list[str]:
    """The files of ``files`` the identifier check reads: no doc, no guidance file, none of dokimi's own."""
    own, prose = frozenset(lexical(p) for p in manifest_paths), frozenset(guidance)
    return [f for f in files if not is_doc(f) and f not in prose and not is_own_file(f, own)]


def is_scan_report(text: str) -> bool:
    """A ``repo_readiness`` report, bare (``--out``) or inside the CLI envelope (``--json``), wherever it lies."""
    version = SCHEMA_VERSIONS["repo_readiness"]
    if (version not in text and "\\u" not in text) or not text.lstrip().startswith("{"):  # `.` spells the dot of the version
        return False
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):  # deeply nested `[` is a data file, not a report
        return False
    data = doc.get("data")
    return doc.get("schema_version") == version or (isinstance(data, dict) and data.get("schema_version") == version)


def _word_pattern(text: str) -> str:
    """``\\w+``, widened for a non-ASCII text by the characters it holds that continue an identifier but may be no ``\\w``: the combining marks (categories Mn and Mc) and the starters such as ``℘`` (U+2118); a separator such as ``·`` (U+00B7) still ends a word. So ``cafe\\u0301_name`` is one word."""
    if text.isascii():
        return r"\w+"
    continuing = {c for c in set(text) if unicodedata.category(c) in ("Mn", "Mc") or c.isidentifier()}
    return rf"[\w{re.escape(''.join(sorted(continuing)))}]+"


def _first_lines(notes: Iterable[tuple[int, str]], pattern: str) -> dict[str, int]:
    """Each word of the ``(line, comment)`` pairs ``notes`` and the line of the first that holds it."""
    placed: dict[str, int] = {}
    for line, note in notes:
        for word in re.findall(pattern, note):
            placed.setdefault(word, line)
    return placed


def comment_words(path: str, text: str) -> dict[str, int]:
    """The words the comments of one file hold, as :func:`corpus_words` reads them, each with its first line."""
    return {} if is_scan_report(text) else _first_lines(comments.split(path, text)[1], _word_pattern(text))


@dataclass
class CorpusWords:
    """The words of the corpus: ``every`` one, and for each word only comments hold the ``(file, line)`` of the first
    such comment (#1863); the ``namespaces`` (scopes: namespaces, types, Rust modules) its code declares (#2106); and for each
    word of the code, comments left out, the files that hold it (``holders``), in the order they were read (#2133)."""

    every: set[str]
    in_comment: dict[str, tuple[str, int]]
    namespaces: frozenset[str]
    holders: dict[str, Sequence[str]]


def corpus_words(files: Iterable[tuple[str, str]]) -> CorpusWords:
    """The words of the ``(path, text)`` files for the identifier check, read a file at a time; a scan report has none.
    A comment is read by the file's suffix (:func:`comments.split`), and declares no namespace."""
    holders: dict[str, Sequence[str]] = {}
    placed: dict[str, tuple[str, int]] = {}
    spaces: set[str] = set()
    for path, text in files:
        if is_scan_report(text):
            continue
        pattern = _word_pattern(text)
        rest, notes = comments.split(path, text)
        _hold(holders, path, set(re.findall(pattern, rest)))
        spaces.update(namespaces.declared(path, rest))
        for word, line in _first_lines(notes, pattern).items():
            placed.setdefault(word, (path, line))
    return CorpusWords(holders.keys() | placed.keys(), {w: at for w, at in placed.items() if w not in holders}, frozenset(spaces), holders)


def _hold(holders: dict[str, Sequence[str]], path: str, words: set[str]) -> None:
    """Add ``path`` to the files of each of ``words``. Most words have one file: they share one tuple, and only a second file makes a list."""
    alone = (path,)
    for word in words:
        held = holders.setdefault(word, alone)
        if isinstance(held, list):
            held.append(path)
        elif held is not alone:
            holders[word] = [*held, path]
