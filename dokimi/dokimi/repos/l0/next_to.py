# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which code spans of a guidance file sit right before or right after the word ``job`` or ``hook`` (#2091, #2086), or right before
``branch`` or ``branches`` (#2208).

``the `X` hook``, ``hook `X` `` and ``job: `X` `` do, and each span of a list does as the list does: ``the `X` and `Y`
hooks``, ``hooks `X`, `Y` and `Z` ``. Only blanks stand between, a line end inside one paragraph too: ``every job sets
`timeout-minutes` `` and ``the hook in `x-y` `` name neither. A word inside a code span is no such word. Only the word after a
span calls it a branch: ``a `release/*` branch`` and ``the `release/*` and `hotfix/*` branches`` do, ``the branch `x` `` does not.

A code span alone in bold, as CommonMark reads it (:func:`~.markdown_masks.bold_code`), is a bold name."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from itertools import groupby
from typing import TYPE_CHECKING, NamedTuple

from dokimi.quote_marks import strip_quote_marks

from .markdown import _SPAN_RE as CODE_SPAN
from .markdown_masks import bold_code

if TYPE_CHECKING:  # mutation-ok[negate-condition]: annotations only, never evaluated, so this import at run time changes nothing
    from .markdown import Pieces

_MARK = "\0"  # stands for a code span: a file with a NUL is binary to the scan, so no text it reads holds one
_JOIN = r"\s*(?:,(?:\s*(?:and|or|&))?|/|&|and|or)\s*"
_RUN = rf"(?P<run>{_MARK}(?:{_JOIN}{_MARK})*)"
_WORDS = {word: re.compile(rf"(?P<before>(?<![\w-]){word}s?:?\s+)?{_RUN}(?=(?P<after>\s+{word}s?(?![\w-]))?)", re.I)
          for word in ("job", "hook")}
_WORDS["branch"] = re.compile(rf"(?P<before>(?!))?{_RUN}(?=(?P<after>\s+branch(?:es)?(?![\w-]))?)", re.I)  # no word before a span counts


class Placed(NamedTuple):
    """A code span, the words of ``job``, ``hook`` and ``branch`` it is next to, and whether it is a bold name."""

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


def called_branches(pieces: Pieces, spans: list[Placed]) -> set[int]:
    """The indexes in ``pieces.spans`` of the code spans the line calls a branch (``spans``: :func:`placed` of ``pieces``).

    The two are matched by line, text and occurrence. ``pieces.spans`` lacks the spans of a path-notation example, which are taken
    from those the line does not call a branch, and holds bold names (``pieces.strong``), which are no code spans."""
    left_out = Counter((p.line, p.text) for p in spans)
    left_out.subtract((n, s) for n, s, _ in pieces.spans)
    called: dict[tuple[int, str], deque[bool]] = defaultdict(deque)
    for p in spans:
        key, branch = (p.line, p.text), "branch" in p.words
        if not branch and left_out[key] > 0:
            left_out[key] -= 1
        else:
            called[key].append(branch)
    return {i for i, (n, s, _) in enumerate(pieces.spans) if i not in pieces.strong and called[n, s] and called[n, s].popleft()}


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
