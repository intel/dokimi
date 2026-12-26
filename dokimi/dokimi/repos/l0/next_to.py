# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which code spans of a guidance file sit right before or right after the word ``job`` or ``hook`` (#2091, #2086).

``the `X` hook``, ``hook `X` `` and ``job: `X` `` do, and each span of a list does as the list does: ``the `X` and `Y`
hooks``, ``hooks `X`, `Y` and `Z` ``. Only blanks stand between, a line end inside one paragraph too: ``every job sets
`timeout-minutes` `` and ``the hook in `x-y` `` name neither. A word inside a code span is no such word.

A code span alone in bold, as CommonMark reads it (:func:`~.markdown_masks.bold_code`), is a bold name."""

from __future__ import annotations

import re
from itertools import groupby
from typing import TYPE_CHECKING, NamedTuple

from dokimi.quote_marks import strip_quote_marks

from .markdown import _SPAN_RE as CODE_SPAN
from .markdown_masks import bold_code

if TYPE_CHECKING:  # mutation-ok[negate-condition]: annotations only, never evaluated, so this import at run time changes nothing
    from .markdown import Pieces

_MARK = "\0"  # stands for a code span: a file with a NUL is binary to the scan, so no text it reads holds one
_JOIN = r"\s*(?:,(?:\s*(?:and|or|&))?|/|&|and|or)\s*"
_WORDS = {word: re.compile(rf"(?P<before>(?<![\w-]){word}s?:?\s+)?(?P<run>{_MARK}(?:{_JOIN}{_MARK})*)(?=(?P<after>\s+{word}s?(?![\w-]))?)", re.I)
          for word in ("job", "hook")}


class Placed(NamedTuple):
    """A code span, the words of ``job`` and ``hook`` it is next to, and whether it is a bold name."""

    line: int
    text: str
    ctx: str  # the text of its line
    words: frozenset[str]
    bold: bool


def placed(pieces: Pieces) -> list[Placed]:
    """Every code span outside a fence, in the order of the file; a span that occurs twice on a line is judged at each place."""
    out: list[Placed] = []
    for _, lines in groupby(pieces.prose, key=lambda p: p[1]):
        spans: list[tuple[int, str, str]] = []
        bodies: list[str] = []
        for n, _, seen, line in lines:
            body, _ = strip_quote_marks(seen)
            spans += [(n, s.strip(), line) for s in CODE_SPAN.findall(body)]
            bodies.append(body)
        rows = [CODE_SPAN.sub(_MARK, body) for body in bodies]
        # a line end is a blank in a paragraph, and a cell border in a table, whose rows may have no outer `|`
        text = ("|" if any(_delimiter(r) for r in rows) else "\n").join(rows)
        near = {word: _near(rx, text) for word, rx in _WORDS.items()}
        paragraph = "\n".join(bodies)
        bold = bold_code(paragraph)
        out += [Placed(n, s, line, frozenset(w for w, at in near.items() if i in at), m.start() in bold)
                # mutation-ok[flip-bool]: CODE_SPAN stops at a line end, so the joined lines have each line's matches and no more
                for i, ((n, s, line), m) in enumerate(zip(spans, CODE_SPAN.finditer(paragraph), strict=True)) if s]
    return out


def _delimiter(row: str) -> bool:
    """The row of a table under its header (``|---|:-:|``, ``:-`` for one column): dashes alone are paragraph text."""
    return ("|" in row or ":" in row) and "-" in row and not row.strip("|:- \t")


def _near(rx: re.Pattern[str], text: str) -> set[int]:
    """The indexes of the marks of ``text`` whose list is next to the word of ``rx``: every mark is in one match."""
    out: set[int] = set()
    first = 0
    for m in rx.finditer(text):
        end = first + m["run"].count(_MARK)
        if m["before"] or m["after"]:
            out.update(range(first, end))
        first = end
    return out
