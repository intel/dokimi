# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""dokimi's own files in a scanned tree: no evidence that a name exists in the code (contract §8)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from ...artifacts import SCHEMA_VERSIONS


def lexical(path: str) -> str:
    """``path`` without empty and ``.`` components (``./a//b`` is ``a/b``); ``..`` stays, since a link may make it matter."""
    return "/".join(part for part in path.split("/") if part not in ("", "."))


def is_own_file(path: str, manifest_paths: frozenset[str]) -> bool:
    """``.dokimi/`` (``scan.toml``, a committed baseline), ``.github/dokimi/scan.toml`` alone and the files the manifest
    was read from, as :func:`lexical` spells them."""
    return path.startswith(".dokimi/") or path == ".github/dokimi/scan.toml" or path in manifest_paths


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
    """``\\w+``, widened for a non-ASCII text by the characters that continue an identifier but are no ``\\w`` (a combining mark), so ``cafe\\u0301_name`` is one word."""
    if text.isascii():
        return r"\w+"
    marks = {c for c in set(text) if not c.isascii() and not c.isalnum() and f"a{c}".isidentifier()}
    return rf"[\w{re.escape(''.join(sorted(marks)))}]+" if marks else r"\w+"


def corpus_words(texts: Iterable[str]) -> set[str]:
    """The words of the files' texts for the identifier check, added to one set a file at a time; a scan report has none."""
    words: set[str] = set()
    for text in texts:
        if not is_scan_report(text):
            words.update(re.findall(_word_pattern(text), text))
    return words
