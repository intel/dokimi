# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The blocks of a Markdown document as CommonMark reads them, from the block tokens of markdown-it-py.

:func:`read` gives the fenced code blocks (info string, line range, content, whether a closing line ends them),
the indented code blocks, the headings and the HTML comment blocks. Lines are 0-based indices into
:func:`lines` of the text, its split at ``\\r\\n``, ``\\r`` and ``\\n`` as markdown-it normalises them (not at the
other ends ``str.splitlines`` takes, such as ``\\f`` or ``\\u2028``): a caller indexes the lines it gets from
:func:`lines`, or text it joined with ``\\n`` from lines that hold no ``\\r`` or ``\\n``. Block quotes and list
items are read as CommonMark reads them; a leading front matter block is not cut, so a caller that reads one
cuts it first. tests/test_markdown_reference.py compares it with its own reading of the tokens (#1672, step 5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from markdown_it import MarkdownIt

# Only the block rules run: the readers need no inline structure, and the inline pass costs more than half the parse.
# mutation-ok[drop-element]: a core rule left on costs time only, the block tokens are the same
_PARSER = MarkdownIt("commonmark").disable(["inline", "text_join"])
_LINE_END = re.compile(r"\r\n|\r|\n")


def lines(text: str) -> list[str]:
    """The lines of ``text`` that :func:`read` counts: split at each ``\\r\\n``, ``\\r`` and ``\\n``. A text that ends
    with a line end gives an empty last line, as ``str.split`` does."""
    return _LINE_END.split(text)


@dataclass(frozen=True)  # mutation-ok[flip-bool]: frozen only refuses an assignment no caller makes
class Fence:
    """A fenced code block: ``start`` is its opening line, ``end`` one past its last line (its closing line, when
    ``closed``). ``content`` is the text CommonMark gives the block: container markers and up to the opener's
    indentation removed from each line."""

    start: int
    end: int
    info: str
    content: str
    closed: bool

    @property
    def lines(self) -> range:
        """Every line of the block, the opening and closing lines included."""
        return range(self.start, self.end)

    @property
    def body(self) -> range:
        """The lines between the opening line and the closing line (or the end of the block)."""
        return range(self.start + 1, self.end - self.closed)


@dataclass(frozen=True)  # mutation-ok[flip-bool]: frozen only refuses an assignment no caller makes
class Heading:
    """An ATX or Setext heading over the lines ``start`` to ``end`` (exclusive), with its level and raw text."""

    start: int
    end: int
    level: int
    text: str


@dataclass(frozen=True)  # mutation-ok[flip-bool]: frozen only refuses an assignment no caller makes
class Blocks:
    """The code, heading and comment blocks of one document, in document order."""

    fences: tuple[Fence, ...]
    indented: tuple[range, ...]
    headings: tuple[Heading, ...]
    comments: tuple[range, ...]

    def fenced(self) -> set[int]:
        """The lines of every fenced block, opening and closing lines included."""
        return {k for fence in self.fences for k in fence.lines}


def _content_lines(content: str) -> int:
    return content.count("\n") + (bool(content) and not content.endswith("\n"))


def read(text: str) -> Blocks:
    """The fenced and indented code blocks, the headings and the HTML comment blocks of ``text``, by index into
    ``lines(text)``."""
    fences: list[Fence] = []
    indented: list[range] = []
    headings: list[Heading] = []
    comments: list[range] = []
    tokens = _PARSER.parse(text)
    for i, tok in enumerate(tokens):
        if tok.map is None:
            continue
        lo, hi = tok.map
        if tok.type == "fence":
            # The block holds its opening line and its content; a line more is the closing fence.
            closed = hi - lo - 1 > _content_lines(tok.content)
            fences.append(Fence(lo, hi, tok.info.strip(), tok.content, closed))
        elif tok.type == "code_block":
            indented.append(range(lo, hi))
        elif tok.type == "heading_open":
            headings.append(Heading(lo, hi, int(tok.tag[1:]), tokens[i + 1].content.strip()))
        elif tok.type == "html_block" and tok.content.lstrip().startswith("<!--"):
            comments.append(range(lo, hi))
    return Blocks(tuple(fences), tuple(indented), tuple(headings), tuple(comments))
