# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Which tracked files the identifier check reads as prose (docs), not as code."""

from __future__ import annotations

import posixpath

# Identifiers found only in prose are not in the code.
DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
BUILD_TXT_NAMES = frozenset({"CMakeLists.txt", "meson_options.txt"})  # build files with a doc suffix: code (#2104)


def is_doc(path: str) -> bool:
    name = posixpath.basename(path)
    pip_txt = name.lower().endswith(".txt") and (name.lower().endswith("requirements.txt") or name.startswith("constraints")
                                                or posixpath.basename(posixpath.dirname(path)) == "requirements")
    if name in BUILD_TXT_NAMES or name.startswith("requirements") or pip_txt:  # a file a build tool or pip reads (#2104)
        return False
    return path.lower().endswith(DOC_SUFFIXES)
