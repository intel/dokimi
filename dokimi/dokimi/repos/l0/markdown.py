# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Split a guidance file into the pieces L0 checks: links, inline code spans, fenced code.

Only structure is recognised here; what a piece claims is decided by the
checks. Line numbers are 1-based, as in an editor.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Container
from dataclasses import dataclass, field

from dokimi.quote_marks import code_indented, strip_quote_marks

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
    parents: dict[int, list[int]] = field(default_factory=dict)  # list item line -> lines of the items it is nested in, nearest first
    item_of: dict[int, int] = field(default_factory=dict)  # continuation line of a list item -> line of its item (its parents are the item's)
    items: set[int] = field(default_factory=set)  # the lines that open a list item, nested or not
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
        self.kinds: dict[int, tuple[str, int, int]] = {}  # indent -> the marker kind, the content column and the quote depth of the item last read there
        self.blank = True  # mutation-ok[flip-bool]: the first line finds no item in ``kinds``, so after_blank has nothing to clear there
        self.open = False  # whether a paragraph is open: the last line was text, not a blank line, a heading, a break or an underline
        self.depth = 0  # the block-quote depth of the last line read
        self.fence: tuple[str, str, int] | None = None  # the run, language and column of a fence the last line opened on an item's opening line, set by ``feed``

    def _scope(self, item: re.Match[str] | None, depth: int) -> None:
        """Leave the block quotes a line at quote ``depth`` is outside of: the items read inside them end. ``item`` is what ``_ITEM_RE`` matched on it.

        A line that is no item, with a paragraph open, stays in the quote (a blank line, a heading or a break only leaves no paragraph open
        for the next line); markdown-it ends the quote at any item.
        """
        if depth < self.depth and self.open and item is None:
            return
        if depth < self.depth:
            self.kinds = {i: kind for i, kind in self.kinds.items() if kind[2] <= depth}
            self.open = False
        self.depth = depth

    def feed(self, line: str, depth: int) -> None:
        """Read a line outside a fence, at block-quote ``depth`` with its markers already removed: set ``opens``, and track the list items in ``kinds``.

        A heading, a thematic break and a setext underline are read relative to the content column of the open item the line reaches.
        """
        after_blank, self.blank = self.blank, not line.strip()
        text = line.expandtabs(4)
        item = _ITEM_RE.match(text)
        self._scope(item, depth)
        indent = len(text) - len(text.lstrip())
        block = text[max((col for _, col, _ in self.kinds.values() if col <= indent), default=0):]
        # a setext underline needs a paragraph above it; short of the content column of the innermost open item it is a lazy line
        underline = _UNDERLINE_RE.fullmatch(block) and self.open and indent >= max((col for _, col, _ in self.kinds.values()), default=0)
        was_open, self.open, self.opens = self.open, False, False
        if not line.strip() or _HEADING_RE.match(block) or _BREAK_RE.fullmatch(block) or underline:
            if line.strip():  # the items whose content the line does not reach end with the paragraph
                self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
            return
        base = max((col for _, col, _ in self.kinds.values() if col <= indent), default=0)
        if not was_open and indent - base >= 4:
            return  # indented code: no paragraph, no item
        self.open = True
        if item is not None and len(item[1]) > 3 and not any(col <= len(item[1]) < col + 4 for _, col, _ in self.kinds.values()):
            item = None  # indented text: it opens no item
        if item is None:
            if after_blank or not was_open:  # a paragraph after a blank line or a line with no paragraph ends the items whose content it does not reach
                self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
            return
        indent, marker = len(item[1]), item[2]
        sibling = min(((i, kind) for i, kind in self.kinds.items() if kind[1] > indent), default=(0, ("", 0, 0)))[1]  # the open item whose content the marker precedes
        first = was_open and sibling[0] != marker[-1]  # it would interrupt the paragraph as the first item of a list
        carries = first and (item[3] is None or (marker[0].isdigit() and int(marker[:-1]) != 1))  # an empty item or a number but 1 cannot
        self.opens = not carries  # a carried line is text of the paragraph, no item
        if not carries:
            self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}  # the sibling it replaces, at whatever indent
            self.kinds[indent] = (marker[-1], _content_col(item), depth)
            self.open, nested, quotes, fence = _opening(text[_content_col(item):], _content_col(item))
            self.kinds.update({i: (kind, col, depth + inside) for i, kind, col, inside in nested})  # the items opened on the same line
            self.depth = depth + quotes
            if fence:
                self.fence = fence  # ``split`` reads the lines up to its close as code

    def end_at_fence(self, line: str) -> None:
        """End the paragraph at the opening fence ``line``: the items whose content it does not reach end, the others stay open."""
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
        self.kinds = {i: kind for i, kind in self.kinds.items() if kind[1] <= indent}
        self.open, self.blank = False, True


def _content_col(item: re.Match[str]) -> int:
    """The column where the content of the list item that ``_ITEM_RE`` matched starts."""
    gap = len(item[3] or "")
    return len(item[1]) + len(item[2]) + (gap if 1 <= gap <= 4 else 1)


def _opening(content: str, col: int) -> tuple[bool, list[tuple[int, str, int, int]], int, tuple[str, str, int] | None]:
    """Whether the content of a list item's opening line, which starts at column ``col``, starts a paragraph, the items it opens, its quotes and its fence.

    An empty item, a heading, a thematic break, indented code and a fence do not. A block quote or a nested item holds what its own content does.
    An item opened on the line is ``(indent, marker kind, content column, block quotes it is in)``; the last is the depth the line ends at.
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
            col += len(content) - len(rest) + (rest[:1] == " ")
            content = rest[rest.startswith(" "):]
            quotes += 1
        else:
            fence = _FENCE_RE.match(content)
            if fence and not quotes and not (fence[1][0] == "`" and "`" in content[fence.end(1):]):  # a backtick fence's info string has no backtick
                return False, nested, quotes, (fence[1], fence[2].lower(), col)
            return True, nested, quotes, None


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


def _add_strong(pieces: Pieces, para: _Paragraph, n: int, line: str, seen: str, body: str, depth: int, root_files: Container[str]) -> str | None:
    """Add the bold name at the head of the list item that opens on line ``n`` to ``spans``, before the code spans of the line.

    A line that opens no item (indented code, a paragraph's continuation) has no name, and neither has one of an HTML
    block: the name is read in ``seen``, the masked line.
    A code span of the line that repeats the name is left out of ``spans``, so the line gives one claim, the
    name, which keeps the directory its parent item names; it goes to ``notation``, since it still anchors a workflow.
    """
    para.feed(body, depth)
    name = strong_names.head(seen, root_files) if para.opens else None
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
    items: list[tuple[int, int]] = []
    para = _Paragraph()
    repeats: list[int] = []  # the indexes in ``spans`` of the code spans that repeat the bold name of their line
    next_line = 1
    mask, paragraphs = read(text)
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
        _nest(items, line, n, out)
        out.prose.append((n, paragraphs.get(n - 1, n - 1) + 1, seen, line))
        prose = _SPAN_RE.sub("", seen)  # not in code
        ref = _REFDEF_RE.match(prose)
        out.links.extend((n, t, line) for t in ([ref.group(1)] if ref else _LINK_RE.findall(prose)))
        name = _add_strong(out, para, n, line, seen, body, depth, root_files)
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
