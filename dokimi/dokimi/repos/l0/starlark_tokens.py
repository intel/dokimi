# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The tokens of a Starlark file (a BUILD file), with the line each starts on, for the Bazel readers of L0."""

from __future__ import annotations

import re
from collections.abc import Iterator

# One Starlark token: a comment, a string (either quote, a prefix, triple quotes), a word, a line end, or one other
# character.
TOKEN = re.compile(r"""(?P<comment>\#[^\n]*)
    |(?P<str>[rRbB]{0,2}(?:\"\"\"(?:\\.|[^\\])*?\"\"\"|'''(?:\\.|[^\\])*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))
    |(?P<id>[A-Za-z_]\w*)|(?P<nl>\n)|(?P<op>\S)""", re.X | re.S)


def spans(text: str, pos: int = 0) -> Iterator[tuple[str, str, bool, int]]:
    """``(kind, value, first_on_line, line)`` per token of Starlark ``text`` from ``pos``; comments and blanks are skipped.

    The value of a string is its body without the quotes; escapes stay as written; ``line`` is where the token starts.
    """
    first = True
    line, last = text.count("\n", 0, pos) + 1, pos
    for m in TOKEN.finditer(text, pos):
        line += text.count("\n", last, m.start())
        last = m.start()
        kind = m.lastgroup or "op"
        if kind == "nl":
            first = True
        elif kind != "comment":
            val = m.group()
            if kind == "str":
                val = val.lstrip("rRbB")
                val = val[3:-3] if val[:3] in ('"""', "'''") else val[1:-1]
            yield kind, val, first, line
            first = False


def tokens(text: str, pos: int = 0) -> Iterator[tuple[str, str, bool]]:
    """``(kind, value, first_on_line)`` per token of Starlark ``text`` from ``pos`` (see :func:`spans`)."""
    for kind, val, first, _ in spans(text, pos):
        yield kind, val, first


def argument(toks: list[tuple[str, str, bool, int]], start: int) -> list[tuple[str, str, int]]:
    """``(kind, value, line)`` of the tokens from ``toks[start]`` to the ``,`` or closing bracket that ends the argument."""
    depth, value = 0, []
    for j in range(start, len(toks)):  # by index: a slice of the rest copies it for every argument
        k, v, _, line = toks[j]
        if k == "op" and v in "([{":
            depth += 1
        elif k == "op" and v in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and k == "op" and v == ",":
            break
        value.append((k, v, line))
    return value
