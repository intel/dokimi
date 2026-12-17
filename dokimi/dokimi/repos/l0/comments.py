# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The comments of a tracked file, read by its suffix without a lexer, for the identifier check (contract §8, #1863)."""

from __future__ import annotations

import re

# A `#define` or `#include` line is code in these, and `//` and `/* */` are their comments.
C_FAMILY = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp", ".tpp", ".inl", ".cl",
            ".java", ".js", ".ts", ".go", ".rs", ".kt", ".swift", ".css")
_C_COMMENT = re.compile(r"^[ \t]*//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)", re.M)  # an unclosed block runs to the end
_HASH_COMMENT = re.compile(r"^[ \t]*#[^\n]*", re.M)


def split(path: str, text: str) -> tuple[str, list[tuple[int, str]]]:
    """``text`` with its comments blanked, and each line of them as ``(line, text)``, 1-based.

    In a file of :data:`C_FAMILY` a comment is a line whose first non-blank characters are ``//``, or a ``/* */``
    block; in any other file a line whose first non-blank character is ``#`` (YAML, TOML, Python, shell, CMake). A
    comment after code on its line (``x = 1  # name``) is code."""
    pattern = _C_COMMENT if path.lower().endswith(C_FAMILY) else _HASH_COMMENT
    found: list[tuple[int, str]] = []
    line, at = 1, 0
    for m in pattern.finditer(text):
        line += text.count("\n", at, m.start())
        at = m.start()
        found.extend((line + k, part) for k, part in enumerate(m.group().split("\n")))
    return (pattern.sub(" ", text) if found else text), found
