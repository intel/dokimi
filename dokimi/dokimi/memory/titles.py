# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where the title of a reference definition ends, for the memory index's link check."""

from __future__ import annotations

import re

_TITLE_CLOSER = {'"': '"', "'": "'", "(": ")"}
_TITLE_BODY = {  # what a closed title holds between the opener and the closer, one line at a time
    '"': re.compile(r"(?:\\.|[^\"\\])*"),
    "'": re.compile(r"(?:\\.|[^'\\])*"),
    "(": re.compile(r"(?:\\.|[^()\\])*"),
}


def title_spans(lines: list[str], begin: list[int], defs: dict[int, re.Match]) -> list[tuple[int, int]]:
    """The offsets in the joined text of each definition's title, for a title closed on its line or the next."""
    out = []
    for k, d in defs.items():
        joined = d.end() > len(lines[k])  # the destination, and so the title, is on line k + 1
        col = d.end(2) - (len(lines[k]) + 1 if joined else 0)
        if (last := title_last_line(lines, k + joined, col)) is not None:
            out.append((begin[k] + d.end(2), begin[last] + len(lines[last])))
    return out


def title_last_line(lines: list[str], row: int, col: int) -> int | None:
    """The line where the title that starts after ``col`` on ``lines[row]`` closes, as a closed title reads it.

    Each line is read once, up to a blank line. The first closer decides: only blanks may follow it on its line.
    """
    rest = lines[row][col:]
    text = rest.lstrip(" \t")  # the destination ends at a blank, so the opener follows one
    if text[:1] not in _TITLE_CLOSER:
        return None
    body, closer = _TITLE_BODY[text[0]], _TITLE_CLOSER[text[0]]
    pos = col + len(rest) - len(text) + 1
    while True:
        line = lines[row]
        stop = body.match(line, pos).end()  # type: ignore[union-attr]  # the body may be empty: it always matches
        if stop < len(line):  # a closer, or what no title holds: a `(`, or a backslash that ends the line
            return row if line[stop] == closer and not line[stop + 1:].strip() else None
        row += 1
        if row == len(lines) or not lines[row].strip():
            return None
        pos = 0
