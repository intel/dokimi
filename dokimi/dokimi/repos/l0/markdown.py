# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Split a guidance file into the pieces L0 checks: links, inline code spans, fenced code.

Only structure is recognised here; what a piece claims is decided by the
checks. Line numbers are 1-based, as in an editor.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections.abc import Container
from dataclasses import dataclass, field

from dokimi.quote_marks import QUOTE_MARK, code_indented, strip_quote_marks

from . import strong_names
from .markdown_masks import blanked, read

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
_ITEM_RE = re.compile(r"^( *)([-*+]|\d{1,9}[.)])(?:([ \t]+)\S|[ \t]*$)")  # group 3 is None for an empty item
_HEADING_RE = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_BREAK_RE = re.compile(r" {0,3}([*_-])(?:[ \t]*\1){2,}[ \t]*")  # a thematic break
_UNDERLINE_RE = re.compile(r" {0,3}(?:-+|=+)[ \t]*")  # a setext heading's underline: one character, so `-=` is text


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
    parents: dict[int, list[int]] = field(default_factory=dict)  # list item line -> the items it is nested in, nearest first
    item_of: dict[int, int] = field(default_factory=dict)  # continuation line of a list item -> its item (its parents are the item's)
    items: set[int] = field(default_factory=set)  # the lines that open a list item, nested or not
    around: dict[int, list[int]] = field(default_factory=dict)  # item holding another opened on its line (-1, -2, ...) -> that line, then the items it is nested in
    strong: set[int] = field(default_factory=set)  # indexes in ``spans`` of a bold name at the head of a list item, a path span only
    dropped: list[tuple[int, int]] = field(default_factory=list)  # (index in ``spans`` it came before, line) of a code span left out for repeating a bold name
    prose: list[tuple[int, int, str, str]] = field(default_factory=list)  # (line, first line of its paragraph or heading, masked text, line text) of each such line, for :mod:`.next_to`


class _Paragraph:
    """Whether a line opens a list item, which decides if a bold name at its head is a claim, or continues a paragraph.

    A blank line, a heading, a thematic break, a setext underline, a fence and a line that opens a list item end the paragraph. An
    ordered item that starts at a number but 1 and is no sibling of an open item (``kinds``) does not: it continues the paragraph,
    and neither does a marker indented four columns or more past every open item's content. A line indented so far, with no
    paragraph open, is indented code: it opens no paragraph and no item. An empty item cannot interrupt a paragraph either, but
    its sibling can; what opens an item's own line decides if a paragraph stays open and which items it opens (``_opening``).
    """

    opens: bool  # whether the last line read opens a list item, set by ``feed``

    def __init__(self) -> None:
        self.kinds: dict[tuple[int, int], tuple[str, int]] = {}  # quote depth and indent in that quote -> the marker kind and the content column of the item last read there
        self.blank = True  # mutation-ok[flip-bool]: the first line finds no item in ``kinds``, so after_blank has nothing to clear there
        self.open = False  # whether a paragraph is open: the last line was text, not a blank line, a heading, a break or an underline
        self.depth = 0  # the block-quote depth of the last line read
        self.fence: tuple[str, str, int] | None = None  # the run, language and column of a fence the last line opened on an item's opening line, set by ``feed``

    def _base(self, depth: int, indent: int) -> int:
        """The content column of the innermost item at quote ``depth`` that a line at column ``indent`` reaches, 0 for none."""
        return max((col for (d, _), (_, col) in self.kinds.items() if d == depth and col <= indent), default=0)

    def _scope(self, text: str, marks: list[int], lazy: bool) -> None:
        """Leave the block quotes a line with the quote ``marks`` is outside of: the items read inside them end.

        A ``lazy`` line (text, and no item) with a paragraph open stays in the quote, unless it is a heading; markdown-it ends
        the quote at any other line.
        A line in a deeper quote opens it, which ends the paragraph outside. A marker short of an open item's content ends that
        item, with the quotes in it: the line opens another quote.
        """
        depth = len(marks)
        left = min((d for (d, _), (_, col) in self.kinds.items() if d < depth and col > marks[d]), default=None)
        if left is not None:
            self.kinds = {at: kind for at, kind in self.kinds.items() if at[0] < left or (at[0] == left and kind[1] <= marks[left])}
            self.depth = left
        # mutation-ok[shift-boundary]: at the depth of the last line there is no quote to leave, so the return changes nothing
        if depth < self.depth and self.open and lazy and not _HEADING_RE.match(text[self._base(depth, len(text) - len(text.lstrip())):]):
            return
        if depth > self.depth:
            self.open = False
        if depth < self.depth:
            self.kinds = {at: kind for at, kind in self.kinds.items() if at[0] <= depth}
            self.open = False
        self.depth = depth

    def _reach(self, indent: int) -> None:
        """End the items of the quote whose content a line at column ``indent`` of it does not reach."""
        self.kinds = {at: kind for at, kind in self.kinds.items() if at[0] < self.depth or kind[1] <= indent}

    def feed(self, text: str, marks: list[int], prose: bool) -> None:
        """Read a line outside a fence, its tabs expanded and its block-quote markers (at the columns ``marks``) removed: set ``opens``, and track the list items in ``kinds``.

        A line that markdown-it reads as no text (not ``prose``: an HTML block, a reference definition) leaves no paragraph open.

        Only the items of the line's own quote are compared with its columns, which are counted from the quote's content.
        A heading, a thematic break and a setext underline are read relative to the content column of the open item the line reaches.
        """
        after_blank, self.blank = self.blank, not text.strip()
        item = _ITEM_RE.match(text)
        if item is not None and len(item[1]) > 3 and not any(d == len(marks) and col <= len(item[1]) < col + 4 for (d, _), (_, col) in self.kinds.items()):
            item = None  # indented text: it opens no item
        self._scope(text, marks, prose and item is None)
        if len(marks) < self.depth:  # text of the quote's paragraph, so `=` or `--` is no underline
            self.opens = False
            return
        indent = len(text) - len(text.lstrip())
        here = {i: kind for (d, i), kind in self.kinds.items() if d == self.depth}
        base = self._base(self.depth, indent)
        block = text[base:]
        # a setext underline needs a paragraph above it; short of the content column of the innermost open item it is a lazy line
        underline = _UNDERLINE_RE.fullmatch(block) and self.open and indent >= max((col for _, col in here.values()), default=0)
        was_open, self.open, self.opens = self.open, False, False
        if _HEADING_RE.match(block) or _BREAK_RE.fullmatch(block) or underline or (item is None and not prose):
            if text.strip():  # the items whose content the line does not reach end with the paragraph
                self._reach(indent)
            return
        if not was_open and indent - base >= 4:
            return  # indented code: no paragraph, no item
        self.open = True
        if item is None:
            if after_blank or not was_open:  # a paragraph after a blank line or a line with no paragraph ends the items whose content it does not reach
                self._reach(indent)
            return
        indent, marker = len(item[1]), item[2]
        # mutation-ok[bump-int,drop-element]: only the marker kind of the default is read, and it equals no marker
        sibling = min(((i, kind) for i, kind in here.items() if kind[1] > indent), default=(0, ("", 0)))[1]  # the open item whose content the marker precedes
        first = was_open and sibling[0] != marker[-1]  # it would interrupt the paragraph as the first item of a list
        carries = first and (item[3] is None or (marker[0].isdigit() and int(marker[:-1]) != 1))  # an empty item or a number but 1 cannot
        self.opens = not carries  # a carried line is text of the paragraph, no item
        if not carries:
            self._reach(indent)  # the sibling it replaces, at whatever indent
            self.kinds[self.depth, indent] = (marker[-1], _content_col(item))
            self.open, nested, quotes, fence = _opening(text[_content_col(item):], _content_col(item))
            self.kinds.update({(self.depth + inside, i): (kind, col) for i, kind, col, inside in nested})  # the items opened on the same line
            self.depth += quotes
            if fence:
                self.fence = fence  # ``split`` reads the lines up to its close as code

    def end_at_fence(self, line: str) -> None:
        """End the paragraph at the opening fence ``line``: the items whose content it does not reach end, the others stay open."""
        text, marks = _quoted(line)
        self.open, self.blank = False, True
        self._scope(text, marks, False)  # mutation-ok[flip-bool]: no paragraph is open here for the line to continue
        self._reach(len(text) - len(text.lstrip()))


def _content_col(item: re.Match[str]) -> int:
    """The column where the content of the list item that ``_ITEM_RE`` matched starts."""
    gap = len(item[3] or "")
    return len(item[1]) + len(item[2]) + (gap if 1 <= gap <= 4 else 1)


def _opening(content: str, col: int) -> tuple[bool, list[tuple[int, str, int, int]], int, tuple[str, str, int] | None]:
    """Whether the content of a list item's opening line, which starts at column ``col``, starts a paragraph, the items it opens, its quotes and its fence.

    An empty item, a heading, a thematic break, indented code and a fence do not. A block quote or a nested item holds what its own content does.
    An item opened on the line is ``(indent, marker kind, content column, block quotes it is in)``, its columns counted from the content of
    its quote; the last is the depth the line ends at.
    A fence outside a quote is ``(its run, its language, the column its lines are indented to)``.
    """
    nested: list[tuple[int, str, int, int]] = []
    quotes = 0
    while True:
        if not content.strip() or _HEADING_RE.match(content) or _BREAK_RE.fullmatch(content) or content.startswith("    "):
            return False, nested, quotes, None
        item = _ITEM_RE.match(content)
        if item is not None:
            nested.append((col + len(item[1]), item[2][-1], col + _content_col(item), quotes))
            col += _content_col(item)
            content = content[_content_col(item):]
        elif content.lstrip().startswith(">"):
            rest = content.lstrip()[1:]
            col = 0
            content = rest[rest.startswith(" "):]
            quotes += 1
        else:
            fence = _FENCE_RE.match(content)
            if fence and not quotes and not (fence[1][0] == "`" and "`" in content[fence.end(1):]):  # a backtick fence's info string has no backtick
                return False, nested, quotes, (fence[1], fence[2].lower(), col)
            return True, nested, quotes, None


def _quoted(line: str) -> tuple[str, list[int]]:
    """``line`` with its tabs expanded, since a tab stops at a column of the whole line, and without its block-quote markers, and the column of each marker in the quote it is in."""
    text = line.expandtabs(4)
    marks: list[int] = []
    start = 0
    while mark := QUOTE_MARK.match(text, start):
        marks.append(text.index(">", start) - start)
        start = mark.end()
    return text[start:], marks


def _nest(stack: list[tuple[int, int, int]], line: str, n: int, pieces: Pieces, textual: bool) -> None:
    """Track the list items open at ``line`` (``stack`` holds ``(content column, item, block-quote depth)``) and record the parents of an item.

    A line can open several items (``- - x``, ``- > - x``): the innermost one, which holds the line's content, is named by the line
    number, each one around it by a negative number of its own (``pieces.around`` holds their line and the items above).
    An item is nested in the nearest open item whose content it starts at or past; one that starts before it is a sibling.
    A line that is no item closes the items whose content it does not reach (a paragraph or heading at the margin closes the
    list) and continues the deepest one left (``item_of``). A block quote is read in the item its marker is in, and
    its own items end with it (``_close_items``). A ``textual`` line, one markdown-it reads as text where no item opens,
    is no item whatever marker it starts with: ``2.`` under a paragraph line continues the paragraph.
    """
    text, depth = _close_items(stack, line)
    item = None if textual else _ITEM_RE.match(text)
    if item is None:
        if text.strip() and stack:
            owner = stack[-1][1]
            pieces.item_of[n] = owner
            if owner in pieces.parents:  # never an item around another: its later lines hold no name it lists
                pieces.parents[n] = pieces.parents[owner]
        return
    pieces.items.add(n)
    col = _content_col(item)
    opened = [(col, depth)] + [(at, depth + quotes) for _, _, at, quotes in _opening(text[col:], col)[1]]
    for at, inside in opened[:-1]:
        name = -len(pieces.around) - 1
        pieces.around[name] = [n, *(above for _, above, _ in reversed(stack))]
        stack.append((at, name, inside))
    if stack:
        pieces.parents[n] = [above for _, above, _ in reversed(stack)]
    stack.append((opened[-1][0], n, opened[-1][1]))


def _close_items(stack: list[tuple[int, int, int]], line: str) -> tuple[str, int]:
    """Close the open items that ``line`` is outside of, and return its text after the block-quote markers (tabs expanded) and its quote depth.

    An item ends at a quote marker, or at text, short of its content, both counted from the content of the quote the item is
    in, and at a line outside that quote. A blank line ends only the items of the quotes it is outside of.
    """
    text, marks = _quoted(line)
    kept, depth = 0, len(marks)
    for d, column in enumerate(marks):
        kept = _reached(stack, kept, d, column)
    kept = _reached(stack, kept, depth, len(text) - len(text.lstrip()) if text.strip() else math.inf)
    del stack[kept:]  # the items of a deeper quote, which the line is outside of
    return text, depth


def _reached(stack: list[tuple[int, int, int]], kept: int, depth: int, indent: float) -> int:
    """How many items of ``stack`` hold a marker or text at column ``indent`` of the quote at ``depth``, the first ``kept`` known to; an item of that quote it does not reach is closed with all it holds."""
    while kept < len(stack) and stack[kept][2] == depth:
        if stack[kept][0] > indent:
            del stack[kept:]
        else:
            kept += 1
    return kept


def _add_strong(pieces: Pieces, para: _Paragraph, n: int, line: str, seen: str, prose: bool, heads: frozenset[int], root_files: Container[str]) -> str | None:
    """Add the bold name at the head of the list item that opens on line ``n`` to ``spans``, before the code spans of the line.

    A line that opens no item (indented code, a paragraph's continuation) has no name, and neither has one of an HTML
    block: the name is read in ``seen``, the masked line, which keeps the markers of a block quote where they are.
    Nor has one on a line where markdown-it starts no paragraph (``heads``): a setext heading, or a fence opened in a quote on
    an item's own line.
    A code span of the line that repeats the name is left out of ``spans``, so the line gives one claim, the
    name, which keeps the directory its parent item names; it goes to ``notation``, since it still anchors a workflow.
    """
    para.feed(*_quoted(line), prose)
    name = strong_names.head(_quoted(seen)[0], root_files) if para.opens and n - 1 in heads else None
    if name is not None:
        pieces.strong.add(len(pieces.spans))
        pieces.spans.append((n, name, line))
    return name


def _item_fence(para: _Paragraph, n: int, seen: str, state: tuple[Fence | None, str, int | None]) -> tuple[Fence | None, str, int | None]:
    """``state`` (the open fence, its run and the column it holds its lines to), or the fence the item that opens on line ``n`` opened on its own line, which holds the lines indented to the item's content.

    A line blanked whole in ``seen`` (one of an HTML block) opens none.
    """
    if para.fence is None:
        return state
    (marker, lang, hold), para.fence = para.fence, None
    return state if blanked(seen) else (Fence(n, lang), marker, hold)


def _leaves(body: str, quote_ended: bool, hold: int | None) -> bool:
    """Whether the line ``body`` ends a fence: its quote ended, or it leaves the item that opened it, which holds the lines indented to column ``hold`` (a blank line stays)."""
    text = body.expandtabs(4)
    return quote_ended or (hold is not None and bool(text.strip()) and len(text) - len(text.lstrip()) < hold)


def _closes(body: str, marker: str, hold: int | None) -> bool:
    """Whether the line ``body`` is the closing run of the fence opened with ``marker``; one an item opened has it at most three columns past ``hold``."""
    text = body.expandtabs(4)
    run = text.strip()
    # mutation-ok[bump-int]: a fence run is one repeated character, so its first and second are the same
    is_run = run.startswith(marker[0] * len(marker)) and not run.strip(marker[0])
    return is_run and (hold is None or len(text) - len(text.lstrip()) - hold < 4)


def _drop(pieces: Pieces, repeats: set[int]) -> None:
    """Remove the spans at the indexes ``repeats``, code spans that repeat a bold name, renumber ``strong`` and note them in ``dropped``."""
    if not repeats:
        return
    keep = [i for i in range(len(pieces.spans)) if i not in repeats]
    pieces.dropped = [(bisect_left(keep, i), pieces.spans[i][0]) for i in sorted(repeats)]
    new = {old: i for i, old in enumerate(keep)}
    pieces.spans = [pieces.spans[i] for i in keep]
    pieces.strong = {new[i] for i in pieces.strong if i in new}


def split(text: str, root_files: Container[str] = frozenset()) -> Pieces:
    """Links and spans outside fences and the code of :func:`~dokimi.repos.l0.markdown_masks.masked`, and every fenced block with its language.

    A bold name at the head of a list item is a span too (``strong``) when it has the shape of a path or is one of ``root_files``.

    A fence in a block quote is read too: its lines lose the quote's markers (a deeper ``>`` is content) and it
    ends with its quote, at the first line with fewer markers, which is then read as any other line.
    """
    out = Pieces()
    depth = 0  # mutation-ok[bump-int]: set at each line outside a fence, before any read
    fence: Fence | None = None
    marker = ""
    hold: int | None = None  # the column a fence an item opened holds its lines to, None for a fence of its own
    items: list[tuple[int, int, int]] = []
    para = _Paragraph()
    repeats: list[int] = []  # the indexes in ``spans`` of the code spans that repeat the bold name of their line
    next_line = 1
    mask, paragraphs, heads, textual = read(text)
    starts = True  # the piece starts a line of the file: after a Unicode separator it does not, and markdown-it reads no fence there
    # mutation-ok[flip-bool]: masked keeps every line end in place, so the two splits have as many pieces
    for chunk, shown in zip(text.splitlines(keepends=True), mask.splitlines(keepends=True), strict=True):
        n = next_line
        first, starts = starts, chunk.endswith(("\r", "\n"))
        next_line += starts
        line = chunk.splitlines()[0]
        seen = shown.splitlines()[0]  # code that CommonMark reads and the span pattern does not is blanked
        body = line
        if fence is not None:
            body, got = strip_quote_marks(line, depth)
            if _leaves(body, got < depth, hold):  # the quote or the item ended, and the fence with it
                out.fences.append(fence)
                fence = None
        if fence is None:
            body, depth = strip_quote_marks(line)
        quoted_code = bool(depth) and code_indented(line, depth)  # four columns after the markers: indented code
        # a line markdown-it reads whole as indented code or HTML, or as paragraph text (a ``` four columns in), opens no fence
        m = None if blanked(seen) or (first and n - 1 in paragraphs) else _FENCE_RE.match(body)
        # mutation-ok[bump-int]: a fence run is one repeated character, and the info word after it holds no backtick
        if m and m.group(1)[0] == "`" and "`" in body[m.end(1):]:
            m = None  # CommonMark: a backtick fence's info string has no backticks, so this is inline code
        if fence is None and m:
            marker = m.group(1)
            fence, hold = Fence(n, m.group(2).lower()), None
            _close_items(items, line)
            para.end_at_fence(line)
            continue
        if fence is not None:
            if not quoted_code and _closes(body, marker, hold):
                out.fences.append(fence)
                fence = None
            else:
                fence.lines.append((n, body))
            continue
        _nest(items, line, n, out, n - 1 in textual)
        out.prose.append((n, paragraphs.get(n - 1, n - 1) + 1, seen, line))
        prose = _SPAN_RE.sub("", seen)  # not in code
        ref = _REFDEF_RE.match(prose)
        out.links.extend((n, t, line) for t in ([ref.group(1)] if ref else _LINK_RE.findall(prose)))
        name = _add_strong(out, para, n, line, seen, n - 1 in paragraphs, heads, root_files)
        _add_spans(out, repeats, n, line, seen, name)
        out.notation.extend((n, s.strip(), line) for m in _PATH_NOTATION.finditer(line) for s in _SPAN_RE.findall(m.group()))
        fence, marker, hold = _item_fence(para, n, seen, (fence, marker, hold))
    if fence is not None:  # unterminated: still checked
        out.fences.append(fence)
    out.notation.extend(out.spans[i] for i in repeats)  # the name stands for them, but each still anchors the workflow a version claim names
    _drop(out, set(repeats))
    return out


def _add_spans(pieces: Pieces, repeats: list[int], n: int, line: str, seen: str, name: str | None) -> None:
    """Add the code spans of line ``n``, as the masked line ``seen`` holds them, to ``spans``, and note in ``repeats`` the indexes of those that repeat its bold ``name``."""
    for s in _SPAN_RE.findall(_PATH_NOTATION.sub("", seen)):
        if s.strip():
            if s.strip() == name:
                repeats.append(len(pieces.spans))
            pieces.spans.append((n, s.strip(), line))
