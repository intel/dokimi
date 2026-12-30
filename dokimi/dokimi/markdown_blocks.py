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
:func:`code_spans` gives the inline code, which no block token holds.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from markdown_it import MarkdownIt

NESTING = 100  # markdown-it's 20 drops a deeper quote or list; the parser recurses, raising RecursionError at several hundred
# Only the block rules run: the readers need no inline structure, and the inline pass costs more than half the parse.
# mutation-ok[drop-element]: a core rule left on costs time only, the block tokens are the same
_PARSER = MarkdownIt("commonmark", {"maxNesting": NESTING}).disable(["inline", "text_join"])
# For the inline content of one block at a time, which `_PARSER` has already told apart from code and HTML.
_INLINE = MarkdownIt("commonmark", {"maxNesting": NESTING})
_LINE_END = re.compile(r"\r\n|\r|\n")
_ADMONITION = re.compile(r" {0,3}(?:!!!|\?\?\?\+?|===)[ \t]")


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

    @property
    def content_lines(self) -> list[str]:
        """The lines of ``content`` as :func:`lines` counts them, without the empty one after a final line end."""
        found = lines(self.content)
        return found[:-1] if found[-1] == "" else found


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
    html: tuple[range, ...]


def _content_lines(content: str) -> int:
    return content.count("\n") + (bool(content) and not content.endswith("\n"))


def read(text: str) -> Blocks:
    """The fenced and indented code blocks, the headings and the HTML comment blocks of ``text``, by index into
    ``lines(text)``."""
    fences: list[Fence] = []
    indented: list[range] = []
    headings: list[Heading] = []
    comments: list[range] = []
    html: list[range] = []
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
        elif tok.type == "html_block":
            html.append(range(lo, hi))
            if tok.content.lstrip().startswith("<!--"):
                comments.append(range(lo, hi))
    return Blocks(tuple(fences), tuple(indented), tuple(headings), tuple(comments), tuple(html))


def fenced_lines(fences: Iterable[Fence]) -> set[int]:
    """The lines of every block of ``fences``, opening and closing lines included."""
    return {k for fence in fences for k in fence.lines}


def _shifted(fence: Fence, by: int) -> Fence:
    return replace(fence, start=fence.start + by, end=fence.end + by)


def _admonition_body(src: list[str], at: int) -> range:
    """The lines after the admonition or tab header at ``at``: blank or indented at least four columns."""
    end = at + 1
    while end < len(src) and (not src[end].strip() or src[end].startswith(("    ", "\t"))):
        end += 1
    while not src[end - 1].strip():  # the header line at ``at`` is not blank, so this stops there
        end -= 1
    return range(at + 1, end)


def _dedented(line: str) -> str:
    return line[1:] if line.startswith("\t") else line[4:] if line.startswith("    ") else line.lstrip()


def _fence_at(src: list[str], at: int, stop: int) -> Fence | None:
    """The fence that line ``at`` opens, if any, read no further than twice its length: a block of many fences is
    not parsed to its end for each of them."""
    size = 1  # mutation-ok[bump-int]: where the reading starts changes its cost only
    while True:
        fences = read("\n".join(src[at:min(at + size, stop)])).fences
        # mutation-ok[shift-boundary]: at exactly `stop`, one more round reads the same lines again
        if not fences or fences[0].closed or at + size >= stop:
            return _shifted(fences[0], at) if fences else None
        size *= 2  # mutation-ok[bump-int]: any factor above 1 gives the same fence


def _html_fences(src: list[str], span: range) -> list[Fence]:
    found: list[Fence] = []
    k = span.start
    while k < span.stop:
        fence = _fence_at(src, k, span.stop) if src[k].lstrip(" ").startswith(("```", "~~~")) else None
        found += [fence] if fence else []
        k = fence.end if fence else k + 1
    return found


def _read_fences(src: list[str], html: bool, level: int = 1) -> list[Fence]:
    blocks = read("\n".join(src))
    found = list(blocks.fences)
    taken = fenced_lines(found).union(*blocks.indented, *blocks.html)
    for k, line in enumerate(src if level < NESTING else ()):
        if _ADMONITION.match(line) and k not in taken and (k == 0 or not src[k - 1].strip()):
            body = _admonition_body(src, k)
            found += (_shifted(f, body.start) for f in _read_fences([_dedented(src[j]) for j in body], html, level + 1))
    if html:
        for span in blocks.html:
            found += _html_fences(src, span)
    return sorted(found, key=lambda f: f.start)


def read_fences(text: str, *, html: bool = False) -> tuple[Fence, ...]:
    """The fenced blocks of :func:`read`, and those in the body of a mkdocs-material admonition (``!!!``, ``???``)
    or content tab (``===``): its lines indented four columns, read with the indentation removed, as the
    docs build reads them. With ``html``, also the fences inside an HTML block (``<details>`` followed by a
    fence with no blank line), which CommonMark takes as HTML. Line numbers are those of ``lines(text)``.
    Bodies are read to 99 levels, as :func:`read` reads quotes: a fence in a deeper one is left out, with no error."""
    return tuple(_read_fences(lines(text), html))


def code_spans(text: str, fences: Iterable[Fence] = ()) -> list[str]:
    """The content of each inline code span of ``text``, in document order, as CommonMark reads it: a line end in it is
    a space. The lines of ``fences`` are left out: CommonMark reads a fence in an admonition body
    (:func:`read_fences`) as paragraph text. Code in an HTML block or in the text of an image is no span."""
    fenced = fenced_lines(fences)
    env: dict[str, Any] = {}  # the link definitions: the label of a defined reference link holds no code span
    found: list[str] = []
    for block in _PARSER.parse(text, env):
        # mutation-ok[drop-clause]: an inline token of the block pass has a map; the clause is for the type checker
        if block.type != "inline" or block.map is None:
            continue
        kept = [line for k, line in enumerate(block.content.split("\n"), block.map[0]) if k not in fenced]
        for inline in _INLINE.parseInline("\n".join(kept), env):
            # mutation-ok[drop-clause]: parseInline sets the children; the clause is for the type checker
            found += [child.content for child in inline.children or () if child.type == "code_inline"]
    return found
