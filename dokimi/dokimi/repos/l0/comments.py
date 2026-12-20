# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The comments of a tracked file, read by its suffix without a lexer, for the identifier check (contract §8, #1863)."""

from __future__ import annotations

import re

# A `#define` or `#include` line is code in these, and `//` and `/* */` are their comments.
C_FAMILY = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp", ".tpp", ".inl", ".cl",
            ".java", ".js", ".ts", ".go", ".rs", ".kt", ".swift", ".css")
# A string (a backslash-newline continues it, an unclosed one ends at its line's end), a C++ raw string (an unclosed one
# runs to the end), a character literal of up to 8 units, and a number, whose digit separator (`1'000`) is no opening quote.
STRING = r'"(?:[^"\\\n]|\\(?:[\s\S]|\Z))*(?:"|(?=\n)|\Z)'
RAW = r'\b(?:u8|[uUL])?R"(?P<delim>[^()\\\s"]{0,16})\((?s:.*?)(?:\)(?P=delim)"|\Z)'
# A Rust raw string `r"..."`, `br#"..."#`, `cr##"..."##` ends at its quote and as many `#` as it opened with (an unclosed one
# runs to the end); a `/*` in it opens no block comment.
RUST_RAW = r'\b(?:b|c)?r(?P<hashes>#*)"(?s:.*?)(?:"(?P=hashes)|\Z)'
CHAR = r"'(?:[^'\\\n]|\\.){1,8}'"
NUMBER = r"\b[0-9](?:[\w.]|'\w)*"
# In `.js` and `.ts` a `'...'` string has any length, and a template literal `...` runs over lines and holds `${`...`}`.
_QUOTED = r"'(?:[^'\\\n]|\\(?:[\s\S]|\Z))*(?:'|(?=\n)|\Z)"
_TEMPLATE_FLAT = r"`(?:[^`\\$]|\\[\s\S]|\$(?!\{))*`"
_TEMPLATE_NESTED = r"`(?:[^`\\$]|\\[\s\S]|\$(?!\{)|\$\{(?:[^`{}]|\{(?:[^`{}]|" + _TEMPLATE_FLAT + r")*\}|" + _TEMPLATE_FLAT + r")*\})*`"
_TEMPLATE = _TEMPLATE_NESTED + r"|`(?:[^`\\]|\\(?:[\s\S]|\Z))*(?:`|\Z)"
# A regex literal follows an operator, an opening bracket or `return`, or starts a line; a quote in it opens no string.
_REGEX = r"(?:^|[=(,:\[!&|?{};]|\breturn\b)[ \t]*/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*"
SCRIPT_SUFFIXES = (".js", ".ts")


def _comments(*literals: str) -> re.Pattern[str]:
    """A line of `//`, or a block (an unclosed one runs to the end); the `literals` and a trailing `//` to its line's end are `code`, so a `/*` in any of them opens no block."""
    code = "|".join((*literals, r"//[^\n]*"))
    return re.compile(rf"^[ \t]*//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|(?P<code>{code})", re.M)


_C_COMMENT = _comments(RAW, NUMBER, STRING, CHAR)
_RUST_COMMENT = _comments(RUST_RAW, NUMBER, STRING, CHAR)
_SCRIPT_COMMENT = _comments(_REGEX, NUMBER, STRING, _QUOTED, _TEMPLATE)
_HASH_COMMENT = re.compile(r"^[ \t]*#[^\n]*", re.M)


_BLOCK_EDGE = re.compile(r"/\*|\*/")


def _rust_block_end(text: str, start: int) -> int:
    """The end of the Rust block comment that opens at ``start``: a ``/*`` inside it nests, so it ends at the ``*/`` that balances the first ``/*`` (an unclosed one runs to the end)."""
    depth = 0
    for edge in _BLOCK_EDGE.finditer(text, start):
        depth += 1 if edge.group() == "/*" else -1
        if depth == 0:
            return edge.end()
    return len(text)


def split(path: str, text: str) -> tuple[str, list[tuple[int, str]]]:
    """``text`` with its comments blanked, and each line of them as ``(line, text)``, 1-based.

    In a file of :data:`C_FAMILY` a comment is a line whose first non-blank characters are ``//``, or a ``/* */``
    block; in any other file a line whose first non-blank character is ``#`` (YAML, TOML, Python, shell, CMake). A
    comment after code on its line (``x = 1  # name``) is code."""
    lower = path.lower()
    pattern = _SCRIPT_COMMENT if lower.endswith(SCRIPT_SUFFIXES) else _RUST_COMMENT if lower.endswith(".rs") else _C_COMMENT if lower.endswith(C_FAMILY) else _HASH_COMMENT
    found: list[tuple[int, str]] = []
    kept: list[str] = []
    line, at, end = 1, 0, 0
    rust = pattern is _RUST_COMMENT
    pos = 0
    while (m := pattern.search(text, pos)) is not None:
        stop = m.end()
        if m.lastgroup != "code" and rust and m.group().startswith("/*"):
            stop = _rust_block_end(text, m.start())
        pos = max(stop, m.start() + 1)
        if m.lastgroup == "code":
            continue
        line += text.count("\n", at, m.start())
        at = m.start()
        found.extend((line + k, part) for k, part in enumerate(text[m.start():stop].split("\n")))
        kept.append(text[end:m.start()])
        end = stop
    kept.append(text[end:])
    return " ".join(kept), found
