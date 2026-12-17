# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read a Claude Code auto-memory directory into entries: the index, topic files, the archive.

Layout (https://code.claude.com/docs/en/memory): ``MEMORY.md`` is the index, every other
``*.md`` is a topic file with optional YAML frontmatter. Files under ``archive/`` are kept outside the index.
"""

from __future__ import annotations

import re
import stat
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cached_property
from html import unescape
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote

import yaml

from dokimi.code_spans import LINE_BREAK, CodeSpan, CodeSpanScanner
from dokimi.digest_entries import children_matching, listed_entries
from dokimi.memory.blocks import (
    FENCE as _FENCE,
    close_ahead,
    closes_fence,
    fence_opener,
    indented_code,
    resume_comment,
    span_closes_ahead,
    span_end,
)
from dokimi.memory.titles import title_spans

INDEX_NAME = "MEMORY.md"
ARCHIVE_DIR = "archive"
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(?:(.*?)\r?\n)??---[ \t]*(?:\r?\n|\Z)", re.S)
_WS = r"[ \t\r]*(?:\n[ \t\r]*)?"  # spaces, and at most one line break: a destination may start on the next line
_MD_LINK = re.compile(r"\]\(" + _WS + r"(<[^>\n]+>|(?:\\\S|[^()\s\\]|\([^()\s]*\))+)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?" + _WS + r"\)")
_MD_REF_DEF = re.compile(  # a definition: label, destination, then nothing or a title (which may run on to the next line)
    r"^ {0,3}\[(?!\^)([^\]\n]+)\]:" + _WS + r"(<[^>\n]+>|\S+)"
    r"(?:[ \t]+[\"'(](?:\\.|\\$|[^\\])*)?\s*$")
_MD_LABEL = re.compile(r"\[([^\[\]\n]+)\]")
_LABEL_ACROSS_LINES = re.compile(r"\[([^\[\]]+)\]")  # used on two joined lines: a label may wrap a line break
_EMPTY_LINK = re.compile(r"\]\(\s*(?:<>\s*)?\)")  # [t]() is an inline link with an empty destination
_ENTITY = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")  # a reference ends in a semicolon
_MD_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
_WIKILINK = re.compile(r"\[\[([^\]\n]+)\]\]")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")  # two letters or more, so a drive path like C:\\x is not a scheme
_BACKTICK_RUN = re.compile(r"(?<!`)`+(?!`)")
_BLANKS = re.compile(_WS)
_FILL = "\x00"  # a blank of the line a link is read on: no space, bracket, parenthesis, quote, backtick or angle bracket, so a blanked span is text there
_ANGLE_LINK = re.compile(r"\]\(" + _WS + r"<[^<>\n]*>(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?" + _WS + r"\)")  # the title grammar of _MD_LINK
_TITLE_CLOSED = re.compile(r"[ \t]+(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))\s*$")


class MemoryStoreError(ValueError):
    """The path is not a memory directory that can be read."""


@dataclass
class MemoryEntry:
    """One memory file. ``path`` is relative to the memory directory, with ``/`` separators."""

    path: str
    text: str
    body: str
    frontmatter: dict | None
    frontmatter_error: str | None = None
    archived: bool = False

    @property
    def name(self) -> str | None:
        value = (self.frontmatter or {}).get("name")
        return str(value) if value else None

    @property
    def type(self) -> str | None:
        """``type`` at the top level, or under ``metadata`` as some writers put it."""
        fm = self.frontmatter or {}
        meta = fm.get("metadata")
        value = fm.get("type") or (meta.get("type") if isinstance(meta, dict) else None)
        return str(value) if value else None

    @property
    def wikilinks(self) -> list[tuple[int, str]]:
        """``(line, target)`` of every ``[[target]]``, 1-based lines of the whole file."""
        return wikilink_targets(self.text.split("\n"))


def wikilink_targets(lines: Iterable[str]) -> list[tuple[int, str]]:
    return [(n, re.split(r"[|#]", m.group(1), maxsplit=1)[0].strip())
            for n, line in enumerate(lines, 1)
            for m in _WIKILINK.finditer(line)]


@dataclass
class MemoryStore:
    """A memory directory: the index (``None`` when absent) and every entry under it."""

    root: Path
    index: MemoryEntry | None
    entries: list[MemoryEntry] = field(default_factory=list)

    def slugs(self) -> dict[str, MemoryEntry]:
        """Every name an entry answers to: its file stem and its ``name``, ``-`` and ``_`` folded."""
        out: dict[str, MemoryEntry] = {}
        for entry in self.entries:
            for key in (Path(entry.path).stem, entry.name):
                if key:
                    out.setdefault(slug(key), entry)
        return out

    def index_targets(self) -> list[tuple[int, str, bool]]:
        """Relative targets in the index, including unused reference definitions."""
        return self.markdown_targets(self.index.text) if self.index else []

    @staticmethod
    def markdown_targets(text: str) -> list[tuple[int, str, bool]]:
        """Return ``(1-based line, decoded target without fragment, checked)`` for non-URL destinations.
        A checked target is an inline link or a reference definition used by a rendered link."""
        source = text.split("\n")
        lines, filled = _blank_blocks(source)  # blanked to the same columns, so a label is read from the raw text
        defs = _definitions(lines)
        used = _used_labels(filled, source, defs)
        found: list[tuple[int, str, bool]] = []
        text = "\n".join(filled)  # a blanked span is text to a link, not a space that ends its destination
        raw = "\n".join(source)
        starts = [m.start() for m in re.finditer("\n", text)]  # a link may run over a line break: find its line by offset
        begin = [0, *(s + 1 for s in starts)]
        titles = title_spans(lines, begin, defs)  # a closed title holds no link
        matches = list(_MD_LINK.finditer(text))
        opened = _closing_openers(text, {m.start() for m in matches})
        title_starts, title_ends = _merged(titles)

        def live(at: int) -> bool:
            i = bisect_right(title_starts, at) - 1
            return at in opened and not (i >= 0 and at < title_ends[i])

        for link in _links(matches, raw, live):
            found.append((bisect_right(starts, link.start()) + 1, link.group(1), True))
        defined: set[str] = set()
        for k, m in sorted(defs.items()):  # the first definition of a label is the one Markdown uses
            label = _label(source[k][m.start(1):m.end(1)])
            if label not in defined:
                found.append((k + 1, m.group(2), label in used))
            defined.add(label)
        out: list[tuple[int, str, bool]] = []
        for n, raw, checked in sorted(found, key=lambda t: t[0]):
            target = unquote(decode_link_destination(raw).split("#", 1)[0])
            if target and not _SCHEME.match(target) and "://" not in target:
                out.append((n, target, checked))
        return out

    def index_links(self) -> list[tuple[int, str]]:
        """``(line, target)`` of every index link that is rendered, i.e. checked: unused definitions are left out."""
        return [(n, target) for n, target, checked in self.index_targets() if checked]


def decode_link_destination(raw: str) -> str:
    """Decode Markdown escapes and entities in a link destination."""
    return _ENTITY.sub(lambda m: unescape(m.group()), _MD_ESCAPE.sub(r"\1", raw.strip("<>")))


def inline_link_destination(line: str, start: int) -> tuple[str, int] | None:
    """Return the destination and link end when a reference starts an inline destination."""
    opener = line.rfind("](", 0, start)
    if opener < 0 or line[opener + 2:start].strip() not in ("", "<"):
        return None
    match = _MD_LINK.match(line, opener)
    if match is not None:
        return decode_link_destination(match[1]), match.end()
    return None


def prose_lines(text: str) -> list[str]:
    """The lines of ``text`` with fenced blocks, HTML comments and code spans blanked: no link lives there."""
    return _blank_blocks(text.split("\n"))[0]


def _blank_blocks(lines: list[str]) -> tuple[list[str], list[str]]:
    """``(blanked, filled)``: the lines with fenced and indented code, HTML comments and code spans blanked to spaces, so every column keeps its place.

    ``filled`` is the same with each blank inside a line as ``_FILL``: the text a link is matched on, where a blanked span is text.

    One scan, so whichever opens first holds the lines after it. A comment that opens a line (up to three
    spaces in) runs to its ``-->``, blank lines included, or to the end of the text. One opened mid-line
    needs a ``-->`` in its paragraph and ends at a blank line, a fence or the next block start.
    """
    out: list[str] = []
    filled: list[str] = []  # the same lines with a blanked span as ``_FILL``, the paragraph above that a link is read on
    fence = ""
    comment = ""  # "", or the kind of the comment the scan is inside: "block" or "inline"
    span = ""  # the backtick run of a code span that runs on over the line break
    in_list = False
    code = False  # the previous line was an indented code line
    closes = close_ahead(lines)
    above = _Above(filled)
    for i, line in enumerate(lines):
        filled.extend(out[len(filled):])  # a line blanked whole keeps its spaces: it starts a block of its own
        above.reach(lines, i)
        opener = fence_opener(line)
        if fence:
            if closes_fence(line, fence):
                fence = ""
            out.append(" " * len(line))
            continue
        source = line
        if comment:
            rest, comment, opener = resume_comment(line, comment, opener)
            if rest is None:
                out.append(" " * len(line))
                continue
            line = rest
        if opener:
            fence = opener
            out.append(" " * len(line))
            continue
        pos = 0
        if span:
            pos = span_end(line, span)
            if pos < 0:
                out.append(" " * len(line))
                continue
            line = " " * pos + line[pos:]
            span = ""
        in_list, code, hidden = indented_code(lines, i, in_list, code and not pos)  # mutation-ok[drop-clause]: a span is open only after a prose line, which clears ``code``
        if hidden and not pos:
            out.append(" " * len(line))
            continue
        line, comment, run = _blank_inline(line, closes[i], pos, above)
        line, span = _open_span(lines, i, line, run)
        out.append(line)
        filled.append(_fill_blanks(source, line))
    filled.extend(out[len(filled):])
    return out, filled


def _links(matches: Iterable[re.Match], raw: str, live: Callable[[int], bool] = lambda _: True) -> list[re.Match]:
    """The links of ``matches`` (read on the filled text) that ``raw`` holds at the same offset, each matched on ``raw``.

    A span is text to the filled match, but its backticks are plain characters of a destination. A raw link may
    run past its filled match: a later match inside it is part of that destination, not a link.
    """
    out: list[re.Match] = []
    end = 0
    for m in matches:
        if m.start() >= end and live(m.start()) and (link := _MD_LINK.match(raw, m.start())) is not None:
            out.append(link)
            end = link.end()
    return out


def _fill_blanks(source: str, blanked: str) -> str:
    """``blanked`` with each space that replaced a non-space of ``source`` as ``_FILL``."""
    if blanked == source:
        return blanked
    return "".join(_FILL if b == " " and not s.isspace() else b for s, b in zip(source, blanked, strict=True))


def _code_span(line: str, pos: int, scan: CodeSpanScanner | None = None) -> CodeSpan | None:
    """The first code span of ``line`` from ``pos`` whose opening backtick is not escaped.

    A span is a backtick run closed by one of the same length on the same line. ``scan`` keeps the runs read
    by an earlier call on the same line (blanking leaves the offsets of the text after ``pos`` as they were).
    """
    scan = scan or CodeSpanScanner(line, pos, stop=LINE_BREAK)
    while (m := scan.find(pos)) is not None:
        if not _escaped(line, m.start()):
            return m
        pos = m.start() + 1
    return None


def _angle_link_end(line: str, pos: int, before: str | _Above = "") -> int | None:
    """End, on ``line``, of the ``](<...>)`` link whose destination holds ``pos``: a backtick there is text, and opens no span.

    Its ``]`` must close an opener in the paragraph, which may begin on the lines above (``before``).
    """
    above = _above(before)
    found = line.rfind("](", 0, pos)
    at = above.head + found if found >= 0 else above.last_open
    if at is None:
        return None
    # mutation-ok[flip-bool]: the cache lives for this one call, and ``final`` only marks a ``](`` dead for the next
    end = _LinkCache(final=True).end(lambda: _Text(above, line), at, above.head + pos)
    return end - above.head if end is not None else None


class _Above:
    """The blanked lines above a line in its paragraph: the shared list ``rows``, which ends there, from ``start``.

    The text a link check reads is ``"\\n".join(rows)``, a newline and the line. This keeps what a check needs of
    it as the scan goes (the offset of each row, the last ``](`` whose link the rows have not settled), so the
    rows are never joined or scanned per line.
    """

    def __init__(self, rows: list[str]) -> None:
        self.rows = rows
        self.start = 0
        self.begins = [0]  # the offset of each row scanned in the text, then of the line after them
        self._open: int | None = None  # the offset of the last ``](`` in the rows scanned, until a read settles its link
        self._open_row = 0  # its row, counted from ``start``  # mutation-ok[bump-int,delete-statement]: read only once _open is set, with the row

    @classmethod
    def of(cls, before: str) -> _Above:
        # mutation-ok[take-branch]: a leading empty row only moves every offset by one
        above = cls(before.split("\n") if before else [])
        above.sync()
        return above

    @property
    def head(self) -> int:
        """The offset of the line in the text."""
        return self.begins[-1]

    def reach(self, lines: list[str], i: int) -> None:
        """Move to line ``i``: a raw blank line or a fence line above it ends the paragraph; a line blanked to spaces does not."""
        if i and (not lines[i - 1].strip() or _FENCE.match(lines[i - 1])):  # mutation-ok[drop-clause]: a reset at line 0 changes nothing
            self.start = i
            self.begins = [0]
            self._open = None
        self.sync()

    def sync(self) -> None:
        """Scan the rows not scanned yet, once each."""
        for j in range(self.start + len(self.begins) - 1, len(self.rows)):
            row = self.rows[j]
            if (k := row.rfind("](")) >= 0:
                self._open = self.begins[-1] + k
                self._open_row = j - self.start
            self.begins.append(self.begins[-1] + len(row) + 1)

    @property
    def last_open(self) -> int | None:
        """The offset of the last ``](`` in the rows whose link they do not settle, or ``None``.

        A line that reads no link (no backtick, no ``](``) never asks, so it never joins the rows.
        """
        self._settle()
        return self._open

    def _settle(self) -> None:
        """Drop the last ``](`` once the rows alone decide its link: it closes in them, or what follows the ``](`` is no ``<``.

        Text added after the rows cannot change either answer, and a link that ends in the rows ends before any line
        below them, so no line reads it again. A link still open stays, and is read from its own row on.
        """
        if self._open is None:
            return
        tail = "\n".join(self.rows[self.start + self._open_row:])
        i = self._open - self.begins[self._open_row]
        if _ANGLE_LINK.match(tail, i):
            self._open = None
        elif (j := _BLANKS.match(tail, i + 2).end()) < len(tail) and tail[j] != "<":  # type: ignore[union-attr]  # _BLANKS matches the empty string
            self._open = None


def _above(before: str | _Above) -> _Above:
    return before if isinstance(before, _Above) else _Above.of(before)


class _Text:
    """The text of the paragraph above and ``line``, read by offset without joining the rows."""

    def __init__(self, above: _Above, line: str) -> None:
        self.above = above
        self.line = line

    def __getitem__(self, i: int) -> str:
        above = self.above
        if i >= above.head:
            return self.line[i - above.head]
        t = bisect_right(above.begins, i) - 1
        row = above.rows[above.start + t]
        return row[i - above.begins[t]] if i - above.begins[t] < len(row) else "\n"

    def tail(self, i: int) -> tuple[str, int]:
        """The text from the row that holds offset ``i`` to the end of the line, and the offset of that row."""
        above = self.above
        if i >= above.head:
            return self.line, above.head
        t = bisect_right(above.begins, i) - 1
        return "\n".join(above.rows[above.start + t:]) + "\n" + self.line, above.begins[t]

    def pieces(self, close: int) -> Iterator[tuple[str, int, int]]:
        """The text before offset ``close``, one row at a time, the last first, as ``(row, start, end)``; the row ``close`` is on ends at it."""
        above = self.above
        if close >= above.head:
            yield self.line, 0, close - above.head
            t = len(above.begins) - 1
        else:
            t = bisect_right(above.begins, close) - 1
            yield above.rows[above.start + t], 0, close - above.begins[t]
        for j in range(above.start + t - 1, above.start - 1, -1):
            yield above.rows[j], 0, len(above.rows[j])


class _LinkCache:
    """What is known of each ``](`` in a paragraph: whether it closes an opener, and the link it starts.

    The text before a ``](`` that the scan has passed no longer changes, so its opener is looked up once. A match
    ends where the text it read ends, so a link that matched stays as it was. With ``final`` the text is
    complete and a ``](`` that did not match never will; otherwise one dies only when its first character
    after the blanks is not ``<``, as no later blank is before it.
    """

    def __init__(self, final: bool) -> None:
        self.final = final
        self._dead: set[int] = set()
        self._opened: set[int] = set()
        self._ends: dict[int, int] = {}

    def end(self, text_of: Callable[[], _Text], i: int, p: int) -> int | None:
        """The end of the link the ``](`` at ``i`` starts when it is past ``p``; ``text_of`` builds the text, only when it is read."""
        if i in self._dead:
            return None
        if i in self._ends:
            return self._ends[i] if self._ends[i] > p else None
        text = text_of()
        if i not in self._opened:
            if not _has_opener(text, i):
                self._dead.add(i)
                return None
            self._opened.add(i)
        tail, shift = text.tail(i)  # the ``](`` and what follows it: the rows above it are not read
        m = _ANGLE_LINK.match(tail, i - shift)
        if m:
            self._ends[i] = m.end() + shift
            return self._ends[i] if self._ends[i] > p else None
        blanks = _BLANKS.match(tail, i - shift + 2)  # mutation-ok[swap-addsub]: a wrong j only marks the ``](`` dead later or never
        # mutation-ok[take-branch]: _BLANKS matches the empty string, so there is always a match
        j = blanks.end() if blanks else i - shift + 2
        # mutation-ok[drop-clause]: a ``](`` not marked dead is read again, with the same answer
        if self.final or (j + shift < p and not tail.startswith("<", j)):
            self._dead.add(i)
        return None


def _unpaired_run(line: str, before: str | _Above = "", linked: str | None = None) -> re.Match | None:
    """The first backtick run left on ``line`` whose first backtick is not escaped and not in a ``<...>`` destination.

    The links are read on ``linked``, the line with a blank as ``_FILL``, not as a space (``line`` when None).
    """
    if "`" not in line:
        return None
    above = _above(before)
    read = line if linked is None else linked
    text = _Text(above, read)
    opens = ([] if above.last_open is None else [above.last_open]) + [above.head + m.start() for m in re.finditer(r"\]\(", read)]
    links = _LinkCache(final=True)

    def in_link(pos: int) -> bool:
        p = above.head + pos
        k = bisect_right(opens, p - 2) - 1
        return k >= 0 and links.end(lambda: text, opens[k], p) is not None

    return next((m for m in _BACKTICK_RUN.finditer(line) if not _escaped(line, m.start()) and not in_link(m.start())), None)


def _open_span(lines: list[str], i: int, line: str, run: re.Match | None) -> tuple[str, str]:
    """``(line, span)``: an unpaired backtick run that closes in a later line of its paragraph blanks the rest of ``line``."""
    if run and span_closes_ahead(lines, i, run.group()):
        return line[:run.start()] + " " * (len(line) - run.start()), run.group()
    return line, ""


class _BlankedLine:
    """``line`` with ranges blanked to spaces, collected as the scan goes and joined once.

    The scan reads the original text from ``pos`` on, which no blank has touched; only the angle-link check
    reads the text before it, and it builds the blanked line when a ``](`` the blanks left may open a link.
    """

    def __init__(self, line: str, above: _Above) -> None:
        self.line = line
        self.above = above
        self.ranges: list[tuple[int, int]] = []
        self._head = above.head
        self._next = 0
        self._last: int | None = None  # the last ``](`` before the scan point that no blank touched
        self._links = _LinkCache(final=False)
        self._prefix = ""  # the blanked line up to ``_ends``, for the ranges before ``_seen``
        self._ends = 0
        self._seen = 0

    @cached_property
    def _found(self) -> list[int]:
        """The offsets of the ``](`` the scan may need, read only when a span is found: the open one above, then the line's."""
        above = self.above.last_open
        return ([] if above is None else [above]) + [self._head + m.start() for m in re.finditer(r"\]\(", self.line)]

    def _advance(self, upto: int) -> None:
        while self._next < len(self._found) and self._found[self._next] + 2 <= upto + self._head:
            self._last = self._found[self._next]
            self._next += 1

    def blank(self, start: int, end: int) -> None:
        self._advance(start)
        while self._next < len(self._found) and self._found[self._next] < end + self._head:
            self._next += 1  # a ``](`` the blank touches is gone
        self.ranges.append((start, end))

    def text(self, upto: int | None = None, fill: str = " ") -> str:
        """The blanked line, or its first ``upto`` characters, joined from the ranges in one pass; a blank is ``fill`` per column."""
        line = self.line if upto is None else self.line[:upto]
        chunks, prev = [], 0
        for a, b in self.ranges:
            chunks += [line[prev:a], fill * (b - a)]
            prev = b
        return "".join(chunks) + line[prev:]

    def _so_far(self) -> str:
        for a, b in self.ranges[self._seen:]:  # the ranges blanked since the last call extend the prefix
            self._prefix += self.line[self._ends:a] + _FILL * (b - a)
            self._ends = b
        self._seen = len(self.ranges)
        return self._prefix + self.line[self._ends:]

    def angle_link_end(self, pos: int) -> int | None:
        """``_angle_link_end`` of the blanked line at ``pos``."""
        self._advance(pos)
        if self._last is None:
            return None
        end = self._links.end(lambda: _Text(self.above, self._so_far()), self._last, self._head + pos)
        return end - self._head if end is not None else None


def _blank_inline(line: str, closes_ahead: bool, pos: int = 0, before: str | _Above = "") -> tuple[str, str, re.Match | None]:
    """Blank the code spans and the comments of ``line``, left to right: whichever starts first holds the text after it.

    ``before`` is the paragraph above, as a string or an ``_Above``.

    Returns the line, the kind of a comment it leaves open, and a backtick run left unpaired on the line (its
    span may close on a later line). A comment opened mid-line with no ``-->`` in its paragraph
    (``closes_ahead`` False) is plain text, as Markdown reads it, so the scan goes on past it.
    """
    scan = CodeSpanScanner(line, pos, stop=LINE_BREAK)
    above = _above(before)
    blanked = _BlankedLine(line, above)
    start = line.find("<!--", pos)
    closed = True  # False once no ``-->`` is left from a comment start on: none is left from a later one
    while True:
        code = _code_span(line, pos, scan)
        if 0 <= start < pos:
            start = line.find("<!--", pos)  # a start the scan has passed; -1 stays -1, as no later read finds one
        if code is None and start < 0:
            out = blanked.text()
            return out, "", _unpaired_run(out, above, blanked.text(fill=_FILL))
        if code is not None and (start < 0 or code.start() < start):
            if (link := blanked.angle_link_end(code.start())) is not None:  # a backtick in the destination is text
                pos = link
                continue
            blanked.blank(code.start(), code.end())
            pos = code.end()
            continue
        end = line.find("-->", start + 2) if closed else -1  # from the second dash: <!--> and <!---> are complete comments too
        closed = end >= 0
        if end >= 0:
            blanked.blank(start, end + 3)
            pos = end + 3
            continue
        block = start <= 3 and not blanked.text(start).strip()
        if block or closes_ahead:
            return blanked.text(start) + " " * (len(line) - start), "block" if block else "inline", None
        pos = start + 4


def _used_labels(lines: list[str], source: list[str], defs: dict[int, re.Match]) -> set[str]:
    """The labels some link uses: ``[label]``, ``[label][]``, ``[text][label]`` (only ``label``). A label is read from ``source``.

    ``lines`` are the filled lines: an inline link is read on them and on ``source``, as ``index_targets`` reads it.
    """
    used: set[str] = set()  # the label that opens a definition is not a use of itself
    for k, line in enumerate(lines):
        d = defs.get(k)
        span_starts, span_ends = _merged([m.span() for m in _links(_MD_LINK.finditer(line), source[k])])  # a label inside a destination or title is no use
        begin = d.end() if d else 0
        if d and d.end() > len(line):  # the destination is on the next line: the label line holds no use
            begin = len(line)
        elif (above := defs.get(k - 1)) and above.end() > len(lines[k - 1]):
            begin = above.end() - len(lines[k - 1]) - 1  # the rest of that definition's line is its title
        labels = list(_MD_LABEL.finditer(line, begin))
        for j, m in enumerate(labels):
            at = bisect_right(span_starts, m.start()) - 1
            inside = at >= 0 and m.start() < span_ends[at]
            text_of_explicit = j + 1 < len(labels) and labels[j + 1].start() == m.end()  # [text][label]: text is no use
            two = line + "\n" + lines[k + 1] if k + 1 < len(lines) else line  # a destination may start on the next line
            raw = source[k] + "\n" + source[k + 1] if k + 1 < len(lines) else source[k]
            escaped = _escaped(line, m.start())  # \[label] opens no reference
            if not inside and not escaped and not text_of_explicit and not _inline_link_at(two, raw, m.end()):  # [t](...) with no valid destination is [t]
                used.add(_label(source[k][m.start(1):m.end(1)]))
    for k, (a, b) in enumerate(zip(lines, lines[1:], strict=False)):  # a label may wrap onto the next line
        pair = f"{a}\n{b}"
        source_pair = f"{source[k]}\n{source[k + 1]}"
        for m in _LABEL_ACROSS_LINES.finditer(pair):
            explicit = pair.startswith("[", m.end()) and not pair.startswith("[]", m.end())
            if "\n" in m.group(1) and not explicit and not _escaped(pair, m.start()) and not _inline_link_at(pair, source_pair, m.end()):
                used.add(_label(source_pair[m.start(1):m.end(1)]))
    return used


def _definitions(lines: list[str]) -> dict[int, re.Match]:
    """The reference definitions by line index. A title that opens and never closes on its line or the next is no definition."""
    out: dict[int, re.Match] = {}
    for k, line in enumerate(lines):
        m = _MD_REF_DEF.match(line) or (k + 1 < len(lines) and _MD_REF_DEF.match(line + "\n" + lines[k + 1]))
        if not m:
            continue
        joined = m.end() > len(line)  # the destination, and so the title, is on line k + 1
        title = (line + "\n" + lines[k + 1])[m.end(2):] if joined else line[m.end(2):]
        if title.strip() and not _TITLE_CLOSED.match(title):
            closer = {'"': '"', "'": "'", "(": ")"}[title.strip()[0]]
            if not _title_closes_below(lines, k + joined, closer):
                continue
        out[k] = m
    return out


def _title_closes_below(lines: list[str], k: int, closer: str) -> bool:
    """Whether the title opened on line ``k`` closes on a later line before a blank line."""
    for line in lines[k + 1:]:
        if not line.strip():
            return False
        if re.search(r"(?<!\\)" + re.escape(closer), line):
            return True
    return False


class _Chars(Protocol):
    def __getitem__(self, i: int, /) -> str: ...


def _escaped(text: _Chars, i: int) -> bool:
    """Whether the character at ``i`` follows an odd number of backslashes."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _pieces(text: str | _Text, close: int) -> Iterator[tuple[str, int, int]]:
    """The text before offset ``close``, one line at a time, the last first, as ``(line, start, end)``: the line ``close`` is on ends at it. The line is not sliced."""
    if isinstance(text, _Text):
        yield from text.pieces(close)
        return
    end = close
    while (nl := text.rfind("\n", 0, end)) >= 0:
        yield text, nl + 1, end
        end = nl
    yield text, 0, end


def _has_opener(text: str | _Text, close: int) -> bool:
    """Whether the ``]`` at ``close`` closes a ``[`` in its paragraph: an escaped ``\\[`` or ``\\]`` is literal text."""
    if _escaped(text, close):
        return False
    depth = 0
    for k, (row, start, end) in enumerate(_pieces(text, close)):
        if k and start == end:
            return False  # a blank line ends the paragraph
        for at in range(end - 1, start - 1, -1):  # backwards, and stops at the opener: the brackets before it are not read
            c = row[at]
            if c not in "[]" or _escaped(row, at):
                continue
            if c == "]":
                depth += 1
            elif depth == 0:
                return True
            else:
                depth -= 1
    return False


def _merged(spans: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
    """The starts and ends of ``spans`` (half-open) with the overlapping ones joined, sorted, for a bisect lookup."""
    starts: list[int] = []
    ends: list[int] = []
    for lo, hi in sorted(spans):
        if ends and lo <= ends[-1]:
            ends[-1] = max(ends[-1], hi)
        else:
            starts.append(lo)
            ends.append(hi)
    return starts, ends


def _closing_openers(text: str, closes: set[int]) -> set[int]:
    """The offsets in ``closes`` for which ``_has_opener`` is true, from one left-to-right pass over ``text`` (#1262)."""
    found: set[int] = set()
    open_count = 0
    for i, c in enumerate(text):
        if c == "\n" and (i == 0 or text[i - 1] == "\n"):
            open_count = 0  # a blank line ends the paragraph
        elif c == "[" and not _escaped(text, i):
            open_count += 1
        elif c == "]" and not _escaped(text, i):
            if open_count:
                if i in closes:
                    found.add(i)
                open_count -= 1
    return found


def _label(text: str) -> str:
    """A reference label as Markdown matches it: whitespace folded, case ignored."""
    return re.sub(r"\s+", " ", text).strip().casefold()


def _inline_link_at(line: str, raw: str, end: int) -> bool:
    """Whether the ``[label]`` ending at ``end`` of the filled ``line`` is followed by a valid inline destination ``(...)``."""
    if not line.startswith("(", end):
        return False
    link = _MD_LINK.match(line, end - 1)
    return bool(link and _links([link], raw)) or _EMPTY_LINK.match(line, end - 1) is not None


def slug(name: str) -> str:
    """The key two spellings of one memory name share: ``project_foo.md`` and ``project-foo``."""
    name = name.strip()
    if name.lower().endswith(".md"):
        name = name[:-3]
    return name.replace("_", "-").lower()


def _entry(root: Path, path: Path, archived: bool, *, strict: bool = False) -> MemoryEntry:
    rel = path.relative_to(root).as_posix()
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:  # one unreadable topic is a finding; an unreadable index is bad input (exit 2)
        if strict or path == root / INDEX_NAME:
            raise MemoryStoreError(f"{path}: unreadable: {exc.strerror or exc}") from None
        return MemoryEntry(rel, "", "", None, f"unreadable: {exc.strerror or exc}", archived)
    return parse_entry(rel, text, archived=archived)


def parse_entry(rel: str, text: str, *, archived: bool = False) -> MemoryEntry:
    """Parse a note's frontmatter from already read text."""
    m = _FRONTMATTER.match(text)
    if not m:
        return MemoryEntry(rel, text, text, None, archived=archived)
    body = text[m.end():]
    try:
        data = yaml.safe_load(m.group(1) or "") or {}
    except Exception as exc:  # noqa: BLE001  # any constructor error (bad date, !!float abc, deep nesting) is this file's finding
        return MemoryEntry(rel, text, body, None, f"frontmatter is not YAML: {exc.__class__.__name__}", archived)
    if not isinstance(data, dict):
        return MemoryEntry(rel, text, body, None, "frontmatter is not a mapping", archived)
    return MemoryEntry(rel, text, body, data, archived=archived)


#: Files a repository root has and a memory directory does not: read as a store, its README and
#: AGENTS.md would be linted as memory entries.
_REPO_MARKERS = (".git", "pyproject.toml", "setup.py", "CMakeLists.txt", "package.json", "Cargo.toml", "go.mod",
                 "MODULE.bazel", "WORKSPACE", "Makefile")


def _check_snapshot_path(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    mode = info.st_mode
    if stat.S_ISLNK(mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise MemoryStoreError(f"{path}: snapshot entries must not be symbolic links or reparse points")
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise MemoryStoreError(f"{path}: snapshot entries must be regular files or directories")
    return False


def _has_kind(path: Path, predicate: Callable[[], bool], *, strict: bool) -> bool:
    if strict:
        _check_snapshot_path(path)
    return predicate()


def read_claude_memory(root: str | Path, *, strict: bool = False) -> MemoryStore:
    """Read a Claude Code memory directory. Strict readers refuse links and unreadable topics."""
    root = Path(root)
    if not _has_kind(root, root.is_dir, strict=strict):
        raise MemoryStoreError(f"{root}: not a directory")
    index_path = root / INDEX_NAME
    has_index = _has_kind(index_path, index_path.is_file, strict=strict)
    if not has_index:
        marker = next((m for m in _REPO_MARKERS if (root / m).exists()), None)
        if marker is not None:
            raise MemoryStoreError(f"{root}: has {marker} and no {INDEX_NAME}, so it looks like a repository, "
                                   "not a memory directory; pass the directory that holds the memory files")
    index = _entry(root, index_path, False, strict=strict) if has_index else None
    try:
        topics = [p for p in children_matching(root, "*") if p.name.lower().endswith(".md")]
    except OSError as exc:  # the store would lint as one with no topic files
        raise MemoryStoreError(f"{root}: cannot list the memory directory: {exc}") from exc
    entries = [_entry(root, p, False, strict=strict) for p in topics
               if p != index_path and _has_kind(p, p.is_file, strict=strict)]
    archive = root / ARCHIVE_DIR
    if _has_kind(archive, archive.is_dir, strict=strict):
        try:
            archived = listed_entries(archive, drop=_check_snapshot_path if strict else None)
        except OSError as exc:  # the store would lint smaller than it is
            raise MemoryStoreError(f"{archive}: cannot list the archive: {exc}") from exc
        entries += [_entry(root, p, True, strict=strict) for p in sorted(archived) if p.name.lower().endswith(".md") and p.is_file()]
    if index is None and not entries:
        raise MemoryStoreError(f"{root}: no {INDEX_NAME} and no *.md files")
    return MemoryStore(root, index, entries)
