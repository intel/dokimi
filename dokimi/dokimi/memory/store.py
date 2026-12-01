# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read a Claude Code auto-memory directory into entries: the index, topic files, the archive.

Layout (https://code.claude.com/docs/en/memory): ``MEMORY.md`` is the index, every other
``*.md`` is a topic file with optional YAML frontmatter (``name``, ``description``, ``type``,
``modified``). Files under ``archive/`` are kept but not linked from the index.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cache, partial
from html import unescape
from pathlib import Path
from urllib.parse import unquote

import yaml

from dokimi.code_spans import LINE_BREAK, CodeSpan, CodeSpanScanner
from dokimi.digest_entries import listed_entries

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
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")  # two letters or more, so a drive path like C:\\x is not a scheme
_LIST_ITEM = re.compile(r" *(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
_BLOCK_START = re.compile(r" {0,3}(?:#{1,6}(?:[ \t]|$)|>)")
_BACKTICK_RUN = re.compile(r"(?<!`)`+(?!`)")
_BLANKS = re.compile(_WS)
_FILL = "\x00"  # a blank of the line a link is read on: no space, bracket, parenthesis, quote, backtick or angle bracket, so a blanked span is text there
_ANGLE_LINK = re.compile(r"\]\(" + _WS + r"<[^<>\n]*>(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?" + _WS + r"\)")  # the title grammar of _MD_LINK
_TITLE_CLOSED = re.compile(r"[ \t]+(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))\s*$")
_TITLE_CLOSER = {'"': '"', "'": "'", "(": ")"}
_TITLE_BODY = {  # what _TITLE_CLOSED reads between the opener and the closer, one line at a time
    '"': re.compile(r"(?:\\.|[^\"\\])*"),
    "'": re.compile(r"(?:\\.|[^'\\])*"),
    "(": re.compile(r"(?:\\.|[^()\\])*"),
}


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
        return [(n, re.split(r"[|#]", m.group(1), maxsplit=1)[0].strip())
                for n, line in enumerate(self.text.split("\n"), 1)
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
        """``(line, target, checked)`` of every relative link in the index (URLs and anchors left out).

        ``checked`` is False for a definition no link uses: it names its file, but is not rendered as a link.
        """
        if self.index is None:
            return []
        source = self.index.text.split("\n")
        lines, filled = _blank_blocks(source)  # blanked to the same columns, so a label is read from the raw text
        defs = _definitions(lines)
        used = _used_labels(filled, source, defs)
        found: list[tuple[int, str, bool]] = []
        text = "\n".join(filled)  # a blanked span is text to a link, not a space that ends its destination
        raw = "\n".join(source)
        starts = [m.start() for m in re.finditer("\n", text)]  # a link may run over a line break: find its line by offset
        begin = [0, *(s + 1 for s in starts)]
        titles = _title_spans(lines, begin, defs)  # a closed title holds no link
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
            target = unquote(_ENTITY.sub(lambda m: unescape(m.group()), _MD_ESCAPE.sub(r"\1", raw.strip("<>"))).split("#", 1)[0])
            if target and not _SCHEME.match(target) and "://" not in target:
                out.append((n, target, checked))
        return out

    def index_links(self) -> list[tuple[int, str]]:
        """``(line, target)`` of every index link that is rendered, i.e. checked: unused definitions are left out."""
        return [(n, target) for n, target, checked in self.index_targets() if checked]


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
    close_ahead = _close_ahead(lines)
    start = 0  # the line the paragraph of line i begins at
    for i, line in enumerate(lines):
        start = _paragraph_start(lines, i, start)
        opener = _fence_opener(line)
        if fence:
            if _closes_fence(line, fence):
                fence = ""
            out.append(" " * len(line))
            continue
        source = line
        if comment:
            rest, comment, opener = _resume_comment(line, comment, opener)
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
            pos = _span_end(line, span)
            if pos < 0:
                out.append(" " * len(line))
                continue
            line = " " * pos + line[pos:]
            span = ""
        in_list, code, hidden = _indented_code(lines, i, in_list, code and not pos)
        if hidden and not pos:
            out.append(" " * len(line))
            continue
        filled.extend(out[len(filled):])  # a line blanked whole keeps its spaces: it starts a block of its own
        above = cache(partial(_paragraph_above, filled, start, i))  # joined only when a link check reads it, and once
        line, comment, run = _blank_inline(line, close_ahead[i], pos, above)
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


def _resume_comment(line: str, comment: str, opener: str) -> tuple[str | None, str, str]:
    """``(line, comment, opener)`` for a line met inside a comment; ``line`` is None while the comment holds all of it."""
    if comment == "inline" and _paragraph_break(line):  # a blank line, a fence or a block start ends it
        return line, "", opener
    end = line.find("-->")
    if end < 0:
        return None, comment, opener
    return " " * (end + 3) + line[end + 3:], "", ""  # the text after the close is prose, not a fence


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


def _title_spans(lines: list[str], begin: list[int], defs: dict[int, re.Match]) -> list[tuple[int, int]]:
    """The offsets in the joined text of each definition's title, for a title closed on its line or the next."""
    out = []
    for k, d in defs.items():
        joined = d.end() > len(lines[k])  # the destination, and so the title, is on line k + 1
        col = d.end(2) - (len(lines[k]) + 1 if joined else 0)
        if (last := _title_last_line(lines, k + joined, col)) is not None:
            out.append((begin[k] + d.end(2), begin[last] + len(lines[last])))
    return out


def _title_last_line(lines: list[str], row: int, col: int) -> int | None:
    """The line where the title that starts after ``col`` on ``lines[row]`` closes, as ``_TITLE_CLOSED`` reads it.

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


def _angle_link_end(line: str, pos: int, before: str = "") -> int | None:
    """End, on ``line``, of the ``](<...>)`` link whose destination holds ``pos``: a backtick there is text, and opens no span.

    Its ``]`` must close an opener in the paragraph, which may begin on the lines above (``before``).
    """
    head = before + "\n" if before else ""
    text = head + line
    p = len(head) + pos
    i = text.rfind("](", 0, p)
    end = _LinkCache(final=True).end(lambda: text, i, p) if i >= 0 else None
    return end - len(head) if end is not None else None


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

    def end(self, text_of: Callable[[], str], i: int, p: int) -> int | None:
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
        m = _ANGLE_LINK.match(text, i)
        if m:
            self._ends[i] = m.end()
            return m.end() if m.end() > p else None
        blanks = _BLANKS.match(text, i + 2)
        j = blanks.end() if blanks else i + 2
        if self.final or (j < p and not text.startswith("<", j)):
            self._dead.add(i)
        return None


def _paragraph_start(lines: list[str], i: int, start: int) -> int:
    """The line the paragraph of line ``i`` begins at, given ``start`` for line ``i - 1``: a raw blank line or fence ends one."""
    return i if i and (not lines[i - 1].strip() or _FENCE.match(lines[i - 1])) else start


def _paragraph_above(out: list[str], start: int, i: int) -> str:
    """The blanked lines of the paragraph that starts at line ``start``, up to line ``i``, joined."""
    return "\n".join(out[start:i])


def _unpaired_run(line: str, before: str | Callable[[], str] = "", linked: str | None = None) -> re.Match | None:
    """The first backtick run left on ``line`` whose first backtick is not escaped and not in a ``<...>`` destination.

    The links are read on ``linked``, the line with a blank as ``_FILL``, not as a space (``line`` when None).
    """
    if not _BACKTICK_RUN.search(line):
        return None  # the paragraph above is read only for a run
    before = before() if callable(before) else before
    head = before + "\n" if before else ""
    text = head + (line if linked is None else linked)
    opens = [m.start() for m in re.finditer(r"\]\(", text)]
    links = _LinkCache(final=True)

    def in_link(pos: int) -> bool:
        p = len(head) + pos
        k = bisect_right(opens, p - 2) - 1
        return k >= 0 and links.end(lambda: text, opens[k], p) is not None

    return next((m for m in _BACKTICK_RUN.finditer(line) if not _escaped(line, m.start()) and not in_link(m.start())), None)


def _open_span(lines: list[str], i: int, line: str, run: re.Match | None) -> tuple[str, str]:
    """``(line, span)``: an unpaired backtick run that closes in a later line of its paragraph blanks the rest of ``line``."""
    if run and _span_closes_ahead(lines, i, run.group()):
        return line[:run.start()] + " " * (len(line) - run.start()), run.group()
    return line, ""


def _span_end(line: str, span: str) -> int:
    """The offset just past the backtick run ``span`` that closes a code span on ``line``, or -1."""
    closer = re.search(r"(?<!`)" + span + r"(?!`)", line)
    return closer.end() if closer else -1


def _indented_code(lines: list[str], i: int, in_list: bool, code: bool) -> tuple[bool, bool, bool]:
    """``(in_list, code, hidden)`` after line ``i``: an indented line outside a list item, after a blank line or code, is code."""
    line = lines[i]
    if not line.strip():
        return in_list, code, False
    prev_blank = i == 0 or not lines[i - 1].strip()
    if _LIST_ITEM.match(line) and (in_list or not line.startswith(("    ", "\t")) or not (prev_blank or code)):
        in_list = True
    elif line[0] not in " \t" and (prev_blank or _BLOCK_START.match(line)):
        in_list = False
    hidden = not in_list and line.startswith(("    ", "\t")) and (prev_blank or code)
    return in_list, hidden, hidden


def _paragraph_break(line: str) -> bool:
    """Whether ``line`` ends the paragraph before it: blank, a fence, a list item, a heading or a quote."""
    return not line.strip() or bool(_fence_opener(line) or _LIST_ITEM.match(line) or _BLOCK_START.match(line))


def _close_ahead(lines: list[str]) -> list[bool]:
    """For each line, whether a ``-->`` follows it in the same paragraph."""
    ahead = [False] * len(lines)
    seen = False
    for i in range(len(lines) - 1, -1, -1):
        ahead[i] = seen
        if _paragraph_break(lines[i]):
            seen = False
        elif "-->" in lines[i]:
            seen = True
    return ahead


def _span_closes_ahead(lines: list[str], i: int, run: str) -> bool:
    """Whether a backtick run of the length of ``run`` closes the code span it opens on line ``i``, within its paragraph."""
    closer = re.compile(r"(?<!`)" + run + r"(?!`)")
    for line in lines[i + 1:]:
        if _paragraph_break(line):
            return False
        if closer.search(line):
            return True
    return False


def _closes_fence(line: str, fence: str) -> bool:
    """Whether ``line`` closes the fence ``fence``: the same character, at least as long, nothing after it."""
    m = _FENCE.match(line)
    return bool(m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line[m.end():].strip())


class _BlankedLine:
    """``line`` with ranges blanked to spaces, collected as the scan goes and joined once.

    The scan reads the original text from ``pos`` on, which no blank has touched; only the angle-link check
    reads the text before it, and it builds the blanked line when a ``](`` the blanks left may open a link.
    """

    def __init__(self, line: str, before: str | Callable[[], str]) -> None:
        self.line = line
        self.before = before
        self.ranges: list[tuple[int, int]] = []
        self._prefix_text = ""  # the paragraph above, newline-terminated, built once, when a blank or a link check first reads it
        self._head = 0
        self._found: list[int] | None = None
        self._next = 0
        self._last: int | None = None  # the last ``](`` before the scan point that no blank touched
        self._links = _LinkCache(final=False)
        self._prefix = ""  # the blanked line up to ``_ends``, for the ranges before ``_seen``
        self._ends = 0
        self._seen = 0

    def _opens(self) -> list[int]:
        if self._found is None:
            before = self.before() if callable(self.before) else self.before
            self._prefix_text = before + "\n" if before else ""
            self._head = len(self._prefix_text)
            self._found = [m.start() for m in re.finditer(r"\]\(", self._prefix_text + self.line)]
        return self._found

    def _advance(self, upto: int) -> None:
        found = self._opens()
        while self._next < len(found) and found[self._next] + 2 <= upto + self._head:
            self._last = found[self._next]
            self._next += 1

    def blank(self, start: int, end: int) -> None:
        self._advance(start)
        found = self._opens()
        while self._next < len(found) and found[self._next] < end + self._head:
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
        end = self._links.end(lambda: self._prefix_text + self._so_far(), self._last, self._head + pos)
        return end - self._head if end is not None else None


def _blank_inline(
    line: str, closes_ahead: bool, pos: int = 0, before: str | Callable[[], str] = ""
) -> tuple[str, str, re.Match | None]:
    """Blank the code spans and the comments of ``line``, left to right: whichever starts first holds the text after it.

    ``before`` is the paragraph above, or a call that builds it: it is called only when a link check needs it.

    Returns the line, the kind of a comment it leaves open, and a backtick run left unpaired on the line (its
    span may close on a later line). A comment opened mid-line with no ``-->`` in its paragraph
    (``closes_ahead`` False) is plain text, as Markdown reads it, so the scan goes on past it.
    """
    scan = CodeSpanScanner(line, pos, stop=LINE_BREAK)
    blanked = _BlankedLine(line, before)
    start = line.find("<!--", pos)
    closed = True  # False once no ``-->`` is left from a comment start on: none is left from a later one
    while True:
        code = _code_span(line, pos, scan)
        if 0 <= start < pos:
            start = line.find("<!--", pos)  # a start the scan has passed; -1 stays -1, as no later read finds one
        if code is None and start < 0:
            out = blanked.text()
            return out, "", _unpaired_run(out, before, blanked.text(fill=_FILL))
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


def _escaped(text: str, i: int) -> bool:
    """Whether the character at ``i`` follows an odd number of backslashes."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _has_opener(text: str, close: int) -> bool:
    """Whether the ``]`` at ``close`` closes a ``[`` in its paragraph: an escaped ``\\[`` or ``\\]`` is literal text."""
    if _escaped(text, close):
        return False
    depth = 0
    for i in range(close - 1, -1, -1):
        c = text[i]
        if c == "\n" and (i == 0 or text[i - 1] == "\n"):
            return False  # a blank line ends the paragraph
        if c == "]" and not _escaped(text, i):
            depth += 1
        elif c == "[" and not _escaped(text, i):
            if depth == 0:
                return True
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


def _fence_opener(line: str) -> str:
    """The fence marker that ``line`` opens, or ``""``: an info string holds no backtick."""
    m = _FENCE.match(line)
    if m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
        return m.group(1)
    return ""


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


def _entry(root: Path, path: Path, archived: bool) -> MemoryEntry:
    rel = path.relative_to(root).as_posix()
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:  # one unreadable topic is a finding; an unreadable index is bad input (exit 2)
        if path == root / INDEX_NAME:
            raise MemoryStoreError(f"{path}: unreadable: {exc.strerror or exc}") from None
        return MemoryEntry(rel, "", "", None, f"unreadable: {exc.strerror or exc}", archived)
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


def read_claude_memory(root: str | Path) -> MemoryStore:
    """Read ``root`` as a Claude Code memory directory; no file is written."""
    root = Path(root)
    if not root.is_dir():
        raise MemoryStoreError(f"{root}: not a directory")
    index_path = root / INDEX_NAME
    if not index_path.is_file():
        marker = next((m for m in _REPO_MARKERS if (root / m).exists()), None)
        if marker is not None:
            raise MemoryStoreError(f"{root}: has {marker} and no {INDEX_NAME}, so it looks like a repository, "
                                   "not a memory directory; pass the directory that holds the memory files")
    index = _entry(root, index_path, False) if index_path.is_file() else None
    entries = [_entry(root, p, False) for p in sorted(root.glob("*.md")) if p.name != INDEX_NAME and p.is_file()]
    archive = root / ARCHIVE_DIR
    if archive.is_dir():
        try:
            archived = listed_entries(archive)
        except OSError as exc:  # the store would lint smaller than it is
            raise MemoryStoreError(f"{archive}: cannot list the archive: {exc}") from exc
        entries += [_entry(root, p, True) for p in sorted(archived) if p.match("*.md") and p.is_file()]
    if index is None and not entries:
        raise MemoryStoreError(f"{root}: no {INDEX_NAME} and no *.md files")
    return MemoryStore(root, index, entries)
