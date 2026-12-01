# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""dokimi's own files in a scanned tree: no evidence that a name exists in the code (contract §8)."""

from __future__ import annotations

import json
import re

from ...artifacts import SCHEMA_VERSIONS


def is_own_file(path: str, manifest_path: str) -> bool:
    """``.dokimi/`` (``scan.toml``, a committed baseline) and the repository's manifest."""
    return path == manifest_path or path.startswith(".dokimi/")


def is_scan_report(text: str) -> bool:
    """A ``repo_readiness`` report, bare (``--out``) or inside the CLI envelope (``--json``), wherever it lies."""
    version = SCHEMA_VERSIONS["repo_readiness"]
    if version not in text or not text.lstrip().startswith("{"):
        return False
    try:
        doc = json.loads(text)
    except ValueError:
        return False
    if not isinstance(doc, dict):
        return False
    data = doc.get("data")
    return doc.get("schema_version") == version or (isinstance(data, dict) and data.get("schema_version") == version)


def code_words(text: str) -> set[str]:
    """The words of one file's text for the identifier check; a scan report has none."""
    return set() if is_scan_report(text) else set(re.findall(r"\w+", text))
