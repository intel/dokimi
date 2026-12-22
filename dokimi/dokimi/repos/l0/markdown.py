# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Split a guidance file into the pieces L0 checks: links, inline code spans, fenced code.

Only structure is recognised here; what a piece claims is decided by the
checks. Line numbers are 1-based, as in an editor.
"""

from __future__ import annotations

import re
from collections.abc import Container
from dataclasses import dataclass, field

from dokimi.quote_marks import code_indented, strip_quote_marks

from . import strong_names

SHELL_LANGS = frozenset({"", "bash", "sh", "shell", "console", "zsh"})  # not `text`: that is output
STARLARK_LANGS = frozenset({"starlark", "bzl", "bazel", "build"})
# Starlark is a Python dialect, so a BUILD snippet is often fenced as Python; such a fence is checked when it reads
# like BUILD code (see ``adapters.reads_as_build``).
PYTHON_LANGS = frozenset({"python", "py", "python3"})

# A target may hold balanced parentheses, as in `a_(b).md`, or be `<in angle brackets>` with spaces;
# a title is "double", 'single' or (parenthesised).
_TITLE = r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?"""
_LINK_RE = re.compile(rf"\]\(\s*(<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))+){_TITLE}\s*\)")
# A reference definition, `[label]: target "title"`, on a line of its own. Not a footnote (`[^1]: text`).
_REFDEF_RE = re.compile(rf"^ {{0,3}}\[(?!\^)[^\]]+\]:\s*(<[^<>\n]*>|\S+){_TITLE}\s*$")
_SPAN_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_PATH_NOTATION = re.compile(
    r"\b(?:for example|for instance|e\.g\.)[:,]?[ \t]+[^`.;\n]{0,100}"
    r"`(?P<path>[^`\s]+/[^`\s]+)`[ \t]+(?:would|could) be (?:referenced|written|expressed) as "
    r"`(?:(?!://)[^`\s])+/(?-i:(?P=path))`", re.I,  # a directory prefix: a URL (``https://host/``) is not one
)
_FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*([\w+-]*)")
_ITEM_RE = re.compile(r"^( *)([-*+]|\d{1,9}[.)])([ \t]+)\S")
_HEADING_RE = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_TICKS_RE = re.compile(r"(\\*)(`+)")


@dataclass
class Fence:
    line: int  # line of the opening fence
    lang: str
    lines: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Pieces:
    links: list[tuple[int, str, str]] = field(default_factory=list)  # (line, target, line text)
    spans: list[tuple[int, str, str]] = field(default_factory=list)  # (line, span, line text)
    # the spans of a path-notation example: no path claim, but still a workflow a version claim on the line names
    notation: list[tuple[int, str, str]] = field(default_factory=list)
    fences: list[Fence] = field(default_factory=list)
    parents: dict[int, list[int]] = field(default_factory=dict)  # list item line -> lines of the items it is nested in, nearest first
    item_of: dict[int, int] = field(default_factory=dict)  # continuation line of a list item -> line of its item (its parents are the item's)
    items: set[int] = field(default_factory=set)  # the lines that open a list item, nested or not
    strong: set[int] = field(default_factory=set)  # indexes in ``spans`` of a bold name at the head of a list item, a path span only


class _Paragraph:
    """The code span a paragraph leaves open across its lines, which hides a bold name at the head of a later line.

    A blank line, a heading, a fence and a line that opens a list item end the paragraph and the span with it. An
    ordered item that starts at a number but 1 and is no sibling of an open item (``kinds``) does not: it continues the paragraph.
    A span that no backtick run closes before the paragraph ends is no span (``ended``): its backticks are text.
    """

    def __init__(self) -> None:
        self.ticks = 0  # the length of the backtick run that opened the span, 0 when none is open
        self.kinds: dict[int, str] = {}  # indent -> the marker kind of the item last read there
        self.blank = True
        self.ended = False  # the last line ended a paragraph that held an open span, which no backtick run closed
        self.closed = False  # the last line closed the span that was open at its start

    def _ends(self, line: str, after_blank: bool) -> bool:
        """Whether ``line`` ends the paragraph before it; it also tracks the list items in ``kinds``."""
        text = line.expandtabs(4)
        item = _ITEM_RE.match(text)
        if not line.strip() or _HEADING_RE.match(text):
            if line.strip():
                self.kinds.clear()
            return True
        if item is None:
            if after_blank and not line[:1].isspace():
                self.kinds.clear()  # a paragraph at the margin ends the list
            return False
        indent, marker = len(item[1]), item[2]
        for deeper in [i for i in self.kinds if i > indent]:
            del self.kinds[deeper]
        carries = not after_blank and marker[0].isdigit() and int(marker[:-1]) != 1 and self.kinds.get(indent) != marker[-1]
        if not carries:
            self.kinds[indent] = marker[-1]
        return not carries

    def feed(self, line: str) -> bool:
        """Read a line outside a fence; whether it starts inside a code span of the paragraph before it."""
        after_blank, self.blank = self.blank, not line.strip()
        end = self._ends(line, after_blank)
        self.ended = end and bool(self.ticks)
        if end:
            self.ticks = 0
        start = carried = self.ticks
        self.closed = False
        for m in _TICKS_RE.finditer(line):
            run = len(m[2]) - (not self.ticks and len(m[1]) % 2)  # a backtick escaped outside a span opens none
            if run and not self.ticks:
                self.ticks = run
            elif run == self.ticks:
                self.closed = self.closed or bool(carried)
                carried = self.ticks = 0
        return bool(start)


def _nest(stack: list[tuple[int, int]], line: str, n: int, pieces: Pieces) -> None:
    """Track the list items open at ``line`` (``stack`` holds ``(content column, line number)``) and record the parents of an item.

    An item is nested in the nearest open item whose content it starts at or past; one that starts before it is a sibling.
    An indented line that is no item closes the deeper items and continues the deepest one whose content it reaches (``item_of``).
    """
    text = line.expandtabs(4)
    item = _ITEM_RE.match(text)
    if item is None:
        if not line.strip():
            return
        if not line[:1].isspace():  # a paragraph or heading ends the list
            stack.clear()
            return
        _close_items(stack, line)
        owner = stack[-1][1] if stack else None
        if owner is not None:
            pieces.item_of[n] = owner
            if owner in pieces.parents:
                pieces.parents[n] = pieces.parents[owner]
        return
    pieces.items.add(n)
    indent = len(item.group(1))
    while stack and stack[-1][0] > indent:
        stack.pop()
    if stack:
        pieces.parents[n] = [ln for _, ln in reversed(stack)]
    gap = len(item.group(3))
    stack.append((indent + len(item.group(2)) + (gap if gap <= 4 else 1), n))


def _close_items(stack: list[tuple[int, int]], line: str) -> None:
    """An opening fence or an indented line closes the open items whose content it does not reach."""
    text = line.expandtabs(4)
    indent = len(text) - len(text.lstrip())
    while stack and stack[-1][0] > indent:
        stack.pop()


def _add_strong(pieces: Pieces, para: _Paragraph, held: list[int], gone: set[int], n: int, line: str, root_files: Container[str]) -> None:
    """Add the bold name at the head of the list item that opens on line ``n`` to ``spans``, before the code spans of the line.

    A name read inside a code span that began on an earlier line waits in ``held`` until the span closes (then it is in ``gone``)
    or the paragraph ends first, when the backticks are text and the name stays. A name that a code span of the same line
    repeats is not added, so the line gives one claim.
    """
    inside = para.feed(line)
    if para.ended:
        held.clear()
    name = strong_names.head(line, root_files)
    if name is not None and name not in {s.strip() for s in _SPAN_RE.findall(_PATH_NOTATION.sub("", line))}:  # a code span of the line with the same text is the claim
        pieces.strong.add(len(pieces.spans))
        pieces.spans.append((n, name, line))
        if inside:
            held.append(len(pieces.spans) - 1)
    if para.closed:
        gone.update(held)
        held.clear()


def _drop(pieces: Pieces, gone: set[int]) -> None:
    """Remove the spans at the indexes ``gone`` and renumber ``strong``."""
    if not gone:
        return
    keep = [i for i in range(len(pieces.spans)) if i not in gone]
    new = {old: i for i, old in enumerate(keep)}
    pieces.spans = [pieces.spans[i] for i in keep]
    pieces.strong = {new[i] for i in pieces.strong if i in new}


def split(text: str, root_files: Container[str] = frozenset()) -> Pieces:
    """Links and spans outside fences, and every fenced block with its language.

    A bold name at the head of a list item is a span too (``strong``) when it has the shape of a path or is one of ``root_files``.

    A fence in a block quote is read too: its lines lose the quote's markers (a deeper ``>`` is content) and it
    ends with its quote, at the first line with fewer markers, which is then read as any other line.
    """
    out = Pieces()
    depth = 0  # mutation-ok[bump-int]: set at each line outside a fence, before any read
    fence: Fence | None = None
    marker = ""
    items: list[tuple[int, int]] = []
    para = _Paragraph()
    held: list[int] = []  # the bold names read inside a code span that has not closed yet
    gone: set[int] = set()  # those that the span then closed over
    next_line = 1
    for chunk in text.splitlines(keepends=True):
        n = next_line
        next_line += chunk.endswith(("\r", "\n"))
        line = chunk.splitlines()[0]
        body = line
        if fence is not None:
            body, got = strip_quote_marks(line, depth)
            if got < depth:  # the quote ended, and the fence with it
                out.fences.append(fence)
                fence = None
        if fence is None:
            body, depth = strip_quote_marks(line)
        quoted_code = bool(depth) and code_indented(line, depth)  # four columns after the markers: indented code
        m = None if quoted_code else _FENCE_RE.match(body)
        # mutation-ok[bump-int]: a fence run is one repeated character, and the info word after it holds no backtick
        if m and m.group(1)[0] == "`" and "`" in body[m.end(1):]:
            m = None  # CommonMark: a backtick fence's info string has no backticks, so this is inline code
        if fence is None and m:
            marker = m.group(1)
            fence = Fence(n, m.group(2).lower())
            _close_items(items, line)
            para = _Paragraph()
            held.clear()
            continue
        if fence is not None:
            # mutation-ok[bump-int]: a fence run is one repeated character, so its first and second are the same
            if not quoted_code and body.strip().startswith(marker[0] * len(marker)) and not body.strip().strip(marker[0]):
                out.fences.append(fence)
                fence = None
            else:
                fence.lines.append((n, body))
            continue
        _nest(items, line, n, out)
        prose = _SPAN_RE.sub("", line)  # not in code
        ref = _REFDEF_RE.match(prose)
        out.links.extend((n, t, line) for t in ([ref.group(1)] if ref else _LINK_RE.findall(prose)))
        _add_strong(out, para, held, gone, n, line, root_files)
        spans = _SPAN_RE.findall(_PATH_NOTATION.sub("", line))
        out.spans.extend((n, s.strip(), line) for s in spans if s.strip())
        out.notation.extend((n, s.strip(), line) for m in _PATH_NOTATION.finditer(line) for s in _SPAN_RE.findall(m.group()))
    if fence is not None:  # unterminated: still checked
        out.fences.append(fence)
    _drop(out, gone)
    return out
