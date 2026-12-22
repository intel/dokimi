# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Split a guidance file into the pieces L0 checks: links, inline code spans, fenced code.

Only structure is recognised here; what a piece claims is decided by the
checks. Line numbers are 1-based, as in an editor.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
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
_BREAK_RE = re.compile(r" {0,3}([*_-])(?:[ \t]*\1){2,}[ \t]*")  # a thematic break
_UNDERLINE_RE = re.compile(r" {0,3}[-=]+[ \t]*")  # a setext heading's underline


@dataclass
class Fence:
    line: int  # line of the opening fence
    lang: str
    lines: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Pieces:
    links: list[tuple[int, str, str]] = field(default_factory=list)  # (line, target, line text)
    spans: list[tuple[int, str, str]] = field(default_factory=list)  # (line, span, line text)
    # the spans of a path-notation example, and a code span that repeats the bold name of its line: no path claim, but still a workflow a version claim on the line names
    notation: list[tuple[int, str, str]] = field(default_factory=list)
    fences: list[Fence] = field(default_factory=list)
    parents: dict[int, list[int]] = field(default_factory=dict)  # list item line -> lines of the items it is nested in, nearest first
    item_of: dict[int, int] = field(default_factory=dict)  # continuation line of a list item -> line of its item (its parents are the item's)
    items: set[int] = field(default_factory=set)  # the lines that open a list item, nested or not
    strong: set[int] = field(default_factory=set)  # indexes in ``spans`` of a bold name at the head of a list item, a path span only
    dropped: list[tuple[int, int]] = field(default_factory=list)  # (index in ``spans`` it came before, line) of a code span left out for repeating a bold name


class _Paragraph:
    """The backtick runs of a paragraph, which pair into code spans that hide a bold name at the head of a later line.

    A blank line, a heading, a thematic break, a setext underline, a fence and a line that opens a list item end the paragraph. An
    ordered item that starts at a number but 1 and is no sibling of an open item (``kinds``) does not: it continues the paragraph,
    and neither does a marker indented four columns or more past every open item's content. A line indented so far, with no
    paragraph open, is indented code: it opens no paragraph and holds no backtick run.
    Its runs pair as CommonMark pairs them (``finish``): a run opens a span at the next run of the same length, and a run with none is text.
    """

    opens: bool  # whether the last line read opens a list item, set by ``_ends``
    heading: bool  # whether the last line read is a heading, set by ``_ends``
    code: bool  # whether the last line read is indented code, which no paragraph is open before, set by ``_ends``

    def __init__(self) -> None:
        self.kinds: dict[int, tuple[str, int]] = {}  # indent -> the marker kind and the content column of the item last read there
        self.blank = True  # mutation-ok[flip-bool]: the first line finds no item in ``kinds``, so after_blank has nothing to clear there
        self.open = False  # whether a paragraph is open: the last line was text, not a blank line, a heading, a break or an underline
        self.runs: list[tuple[int, int, int]] = []  # (line, length, 1 when an odd run of backslashes escapes its first backtick)
        self.names: list[tuple[int, int]] = []  # (line, index in ``spans``) of the bold names at the head of the lines

    def _ends(self, line: str, after_blank: bool) -> bool:
        """Whether ``line`` ends the paragraph before it; it also tracks the list items in ``kinds``.

        A heading, a thematic break and a setext underline are read relative to the content column of the open item the line reaches.
        """
        text = line.expandtabs(4)
        item = _ITEM_RE.match(text)
        indent = len(text) - len(text.lstrip())
        block = text[max((col for _, col in self.kinds.values() if col <= indent), default=0):]
        underline = _UNDERLINE_RE.fullmatch(block) and (not self.kinds or line[:1].isspace())  # at the margin of a list it is text
        was_open, self.open, self.opens, self.code = self.open, False, False, False
        self.heading = bool(_HEADING_RE.match(block))
        if not line.strip() or self.heading or _BREAK_RE.fullmatch(block) or underline:
            if line.strip():  # the items whose content the line does not reach end with the paragraph
                self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
            return True
        base = max((col for _, col in self.kinds.values() if col <= indent), default=0)
        if not was_open and indent - base >= 4:
            self.code = True  # indented code: no paragraph, no backtick run, no item
            return True  # mutation-ok[flip-bool]: no paragraph is open here, and the line holds no run, so ``finish`` has nothing to pair either way
        self.open = True
        if item is not None and len(item[1]) > 3 and not any(col <= len(item[1]) < col + 4 for _, col in self.kinds.values()):
            item = None  # indented text: it opens no item
        if item is None:
            if after_blank:  # a paragraph after a blank line ends the items whose content it does not reach
                self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
            return False  # mutation-ok[return-none]: the only caller tests the result for truth, and None is false
        indent, marker = len(item[1]), item[2]
        for deeper in [i for i in self.kinds if i > indent]:
            del self.kinds[deeper]
        carries = was_open and marker[0].isdigit() and int(marker[:-1]) != 1 and (self.kinds.get(indent) or ("",))[0] != marker[-1]
        self.opens = not carries  # a carried line is text of the paragraph, no item
        if not carries:
            self.kinds[indent] = (marker[-1], _content_col(item))
        return not carries

    def feed(self, line: str, n: int) -> set[int]:
        """Read line ``n``, outside a fence; the indexes of the bold names that the paragraph it ends held inside a code span."""
        after_blank, self.blank = self.blank, not line.strip()
        gone = self.finish() if self._ends(line, after_blank) else set()
        if not (self.heading or self.code):  # a heading is a paragraph of its own, and indented code holds no span
            self.runs.extend((n, len(m[2]), len(m[1]) % 2) for m in _TICKS_RE.finditer(line))
        return gone

    def end_at_fence(self, line: str) -> set[int]:
        """End the paragraph at the opening fence ``line``: the items whose content it does not reach end, the others stay open."""
        gone = self.finish()
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
        self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
        self.open, self.blank = False, True
        return gone

    def finish(self) -> set[int]:
        """End the paragraph: the indexes of the bold names that lie inside one of its code spans, from a line before it to its closer."""
        runs, names = self.runs, self.names
        self.runs, self.names = [], []
        by_length: dict[int, list[int]] = {}
        for k, (_, length, _) in enumerate(runs):
            by_length.setdefault(length, []).append(k)
        opened: list[int] = []  # the lines where a span opens, and where it closes, in order
        closed: list[int] = []
        k = 0
        while k < len(runs):
            line, length, escaped = runs[k]
            same = by_length.get(length - escaped, [])  # a backtick escaped outside a span opens none
            after = bisect_right(same, k)
            if after < len(same):
                opened.append(line)
                closed.append(runs[same[after]][0])
                k = same[after]
            k += 1
        return {i for n, i in names if (s := bisect_left(opened, n) - 1) >= 0 and n <= closed[s]}


def _content_col(item: re.Match[str]) -> int:
    """The column where the content of the list item that ``_ITEM_RE`` matched starts."""
    gap = len(item[3])
    return len(item[1]) + len(item[2]) + (gap if gap <= 4 else 1)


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
    stack.append((_content_col(item), n))


def _close_items(stack: list[tuple[int, int]], line: str) -> None:
    """An opening fence or an indented line closes the open items whose content it does not reach."""
    text = line.expandtabs(4)
    indent = len(text) - len(text.lstrip())
    while stack and stack[-1][0] > indent:
        stack.pop()


def _add_strong(pieces: Pieces, para: _Paragraph, gone: set[int], n: int, line: str, body: str, root_files: Container[str]) -> str | None:
    """Add the bold name at the head of the list item that opens on line ``n`` to ``spans``, before the code spans of the line.

    A name waits in the paragraph until it ends: it is in ``gone`` when a code span that began on an earlier line closes at or
    after it, and stays when the backticks are text. A line that opens no item (indented code, a paragraph's continuation) has no name.
    A code span of the line that repeats the name is left out of ``spans`` once the name stays, so the line gives one claim, the
    name, which keeps the directory its parent item names; it goes to ``notation``, since it still anchors a workflow.
    """
    gone.update(para.feed(body, n))
    name = strong_names.head(line, root_files) if para.opens else None
    if name is not None:
        pieces.strong.add(len(pieces.spans))
        pieces.spans.append((n, name, line))
        para.names.append((n, len(pieces.spans) - 1))
    return name


def _drop(pieces: Pieces, gone: set[int], repeats: set[int]) -> None:
    """Remove the spans at the indexes ``gone`` and renumber ``strong``; ``repeats`` of them, code spans that repeat a bold name, go to ``dropped``."""
    if not gone:
        return
    keep = [i for i in range(len(pieces.spans)) if i not in gone]
    pieces.dropped = [(bisect_left(keep, i), pieces.spans[i][0]) for i in sorted(repeats)]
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
    gone: set[int] = set()  # the bold names that a code span of an earlier line closed over
    repeats: dict[int, list[int]] = {}  # index of a bold name in ``spans`` -> the indexes of the code spans of its line that repeat it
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
            gone.update(para.end_at_fence(line))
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
        name = _add_strong(out, para, gone, n, line, body, root_files)
        _add_spans(out, repeats, n, line, name)
        out.notation.extend((n, s.strip(), line) for m in _PATH_NOTATION.finditer(line) for s in _SPAN_RE.findall(m.group()))
    if fence is not None:  # unterminated: still checked
        out.fences.append(fence)
    gone |= para.finish()
    kept = {i for head, found in repeats.items() if head not in gone for i in found}  # the name stands for them
    out.notation.extend(out.spans[i] for i in sorted(kept))  # but each still anchors the workflow a version claim names
    _drop(out, gone | kept, kept)
    return out


def _add_spans(pieces: Pieces, repeats: dict[int, list[int]], n: int, line: str, name: str | None) -> None:
    """Add the code spans of line ``n`` to ``spans``, and note in ``repeats`` those that repeat its bold ``name``, the last span added."""
    head = len(pieces.spans) - 1
    for s in _SPAN_RE.findall(_PATH_NOTATION.sub("", line)):
        if s.strip():
            if s.strip() == name:
                repeats.setdefault(head, []).append(len(pieces.spans))
            pieces.spans.append((n, s.strip(), line))
