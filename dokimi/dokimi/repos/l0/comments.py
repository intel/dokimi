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
# A Rust character literal holds one character or one escape (`'\n'`, `'\x41'`, `'\u{1F600}'`), so the `'a` of a lifetime
# closes no literal: `<'a>('"')` has no character literal `'a>('`.
RUST_CHAR = r"'(?:[^'\\\n]|\\(?:u\{[0-9A-Fa-f_]{1,6}\}|x[0-9A-Fa-f]{2}|[^\n]))'"
NUMBER = r"\b[0-9](?:[\w.]|'\w)*"
# In `.js` and `.ts` a `'...'` string has any length, and a template literal `...` runs over lines and holds `${`...`}`.
_QUOTED = r"'(?:[^'\\\n]|\\(?:[\s\S]|\Z))*(?:'|(?=\n)|\Z)"
_TEMPLATE_FLAT = r"`(?:[^`\\$]|\\[\s\S]|\$(?!\{))*`"
_TEMPLATE_NESTED = r"`(?:[^`\\$]|\\[\s\S]|\$(?!\{)|\$\{(?:[^`{}]|\{(?:[^`{}]|" + _TEMPLATE_FLAT + r")*\}|" + _TEMPLATE_FLAT + r")*\})*`"
_TEMPLATE = _TEMPLATE_NESTED + r"|`(?:[^`\\]|\\(?:[\s\S]|\Z))*(?:`|\Z)"
# A regex literal follows an operator, an opening bracket or `return`, or starts a line; a quote in it opens no string.
_REGEX = r"(?:^|[=(,:\[!&|?{};]|\breturn\b)[ \t]*/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*"
SCRIPT_SUFFIXES = (".js", ".ts")
# A block comment nests in these (a C one ends at its first `*/`).
NESTING_SUFFIXES = (".rs", ".kt", ".swift")
# A Go raw string `...` has no escape and runs over lines (an unclosed one runs to the end).
_GO_RAW = r"`[^`]*(?:`|\Z)"
# A Java text block or Swift multi-line string (triple quotes) runs over lines and has escapes, a Kotlin one has none.
# A Swift string opened with `#"` ends at `"#` (as many `#` as it opened with), or at its line's end when single-line.
_BLOCK_STRING = r'"""(?:[^"\\]|\\(?:[\s\S]|\Z)|"(?!""))*(?:"""|\Z)'
# A Kotlin one ends at the last three quotes of a run of three or more.
_KOTLIN_BLOCK_STRING = r'"""(?s:.*?)(?:"{3,}|\Z)'
# In a hashed Swift string a backslash and as many `#` as it opened with start an escape, so `\#"` is no closing quote.
_SWIFT_HASHED = (r'(?P<multi>#+)"""(?:\\(?P=multi)[\s\S]|(?!"""(?P=multi))[\s\S])*(?:"""(?P=multi)|\Z)'
                 r'|(?P<single>#+)"(?:\\(?P=single)[^\n]|[^\n"]|"(?!(?P=single)))*(?:"(?P=single)|(?=\n)|\Z)')
# A Kotlin `${...}` template or a Swift `\(...)` interpolation holds code, so a string in it does not end the outer one.
# Each holds brackets two deep; a Swift `\(` is no plain escape, or an unclosed string backtracks exponentially.
_BRACES = r'\{(?:[^"{}\n]|\{(?:[^"{}\n]|' + STRING + r')*\}|' + STRING + r')*\}'
_PARENS = r'\((?:[^"()\n]|\((?:[^"()\n]|' + STRING + r')*\)|' + STRING + r')*\)'
_KOTLIN_TEMPLATE = r'"(?:[^"\\\n$]|\\[\s\S]|\$(?!\{)|\$\{(?:[^"{}\n]|' + _BRACES + '|' + STRING + r')*\})*"'
_SWIFT_INTERPOLATION = r'"(?:[^"\\\n]|\\\((?:[^"()\n]|' + _PARENS + '|' + STRING + r')*\)|\\[^(])*"'


def _comments(*literals: str) -> re.Pattern[str]:
    """A line of `//`, or a block (an unclosed one runs to the end); the `literals` and a trailing `//` to its line's end are `code`, so a `/*` in any of them opens no block."""
    code = "|".join((*literals, r"//[^\n]*"))
    return re.compile(rf"^[ \t]*//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|(?P<code>{code})", re.M)


_C_COMMENT = _comments(RAW, NUMBER, STRING, CHAR)
_RUST_COMMENT = _comments(RUST_RAW, NUMBER, STRING, RUST_CHAR)
_GO_COMMENT = _comments(_GO_RAW, NUMBER, STRING, CHAR)
_JAVA_COMMENT = _comments(_BLOCK_STRING, RAW, NUMBER, STRING, CHAR)
_KOTLIN_COMMENT = _comments(_KOTLIN_BLOCK_STRING, RAW, NUMBER, _KOTLIN_TEMPLATE, STRING, CHAR)
_SWIFT_COMMENT = _comments(_SWIFT_HASHED, _BLOCK_STRING, RAW, NUMBER, _SWIFT_INTERPOLATION, STRING, CHAR)
_SCRIPT_COMMENT = _comments(_REGEX, NUMBER, STRING, _QUOTED, _TEMPLATE)
_HASH_COMMENT = re.compile(r"^[ \t]*#[^\n]*", re.M)
_BY_SUFFIX = ((SCRIPT_SUFFIXES, _SCRIPT_COMMENT), ((".rs",), _RUST_COMMENT), ((".go",), _GO_COMMENT), ((".java",), _JAVA_COMMENT),
              ((".kt",), _KOTLIN_COMMENT), ((".swift",), _SWIFT_COMMENT), (C_FAMILY, _C_COMMENT))


# The strings of a file whose comments are `#` lines: a triple-quoted one runs over lines, and in shell and CMake any does
_TRIPLE = (_BLOCK_STRING, _BLOCK_STRING.replace('"', "'"))
_HASH_STRING = re.compile(rf"(?<![^ \t\n])#[^\n]*|(?P<code>{'|'.join((*_TRIPLE, STRING, _QUOTED))})")
_SHELL_SUFFIXES = (".sh", ".bash", ".zsh", ".cmake", "cmakelists.txt")
_SHELL_STRING = re.compile(r"""\\[\s\S]|(?<![^ \t\n])#[^\n]*|(?P<code>"(?:[^"\\]|\\(?:[\s\S]|\Z))*(?:"|\Z)|'[^']*(?:'|\Z))""")
# A Rust string runs over lines too
_RUST_STRINGS = _comments(RUST_RAW, NUMBER, r'''"(?:[^"\\]|\\(?:[\s\S]|\Z))*(?:"|\Z)''', RUST_CHAR)

_BLOCK_EDGE = re.compile(r"/\*|\*/")


def _nested_block_end(text: str, start: int) -> int:
    """The end of the Rust, Kotlin or Swift block comment that opens at ``start``: a ``/*`` inside it nests, so it ends at the ``*/`` that balances the first ``/*`` (an unclosed one runs to the end)."""
    depth = 0
    for edge in _BLOCK_EDGE.finditer(text, start):
        depth += 1 if edge.group() == "/*" else -1
        if depth == 0:
            return edge.end()
    return len(text)


def unquoted(path: str, code: str) -> str:
    """``code``, the text :func:`split` left of a file, with its strings blanked too, and in :data:`C_FAMILY` a trailing ``//``."""
    lower = path.lower()
    pattern = _SHELL_STRING if lower.endswith(_SHELL_SUFFIXES) else _HASH_STRING
    if lower.endswith(".rs"):
        pattern = _RUST_STRINGS
    else:
        pattern = next((found for suffixes, found in _BY_SUFFIX if lower.endswith(suffixes)), pattern)
    return pattern.sub(lambda m: " " if m.lastgroup == "code" else m[0], code)


def split(path: str, text: str) -> tuple[str, list[tuple[int, str]]]:
    """``text`` with its comments blanked, and each line of them as ``(line, text)``, 1-based.

    In a file of :data:`C_FAMILY` a comment is a line whose first non-blank characters are ``//``, or a ``/* */``
    block; in any other file a line whose first non-blank character is ``#`` (YAML, TOML, Python, shell, CMake). A
    comment after code on its line (``x = 1  # name``) is code."""
    lower = path.lower()
    pattern = _HASH_COMMENT
    for suffixes, candidate in _BY_SUFFIX:
        if lower.endswith(suffixes):
            pattern = candidate
            break
    found: list[tuple[int, str]] = []
    kept: list[str] = []
    line, at, end = 1, 0, 0
    nests = lower.endswith(NESTING_SUFFIXES)
    pos = 0
    while (m := pattern.search(text, pos)) is not None:
        if m.lastgroup == "code":
            pos = m.end()
            continue
        stop = m.end()
        if nests and m.group().startswith("/*"):
            stop = _nested_block_end(text, m.start())
        pos = stop
        line += text.count("\n", at, m.start())
        at = m.start()
        found.extend((line + k, part) for k, part in enumerate(text[m.start():stop].split("\n")))
        kept.append(text[end:m.start()])
        end = stop
    kept.append(text[end:])
    return " ".join(kept), found
