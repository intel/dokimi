# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where a ``catalog check`` finding sits in a ``SKILL.md``: the 1-based line the finding row carries (#942)."""

from __future__ import annotations

import ast
import re
from functools import lru_cache
from typing import Optional

from .skill_markdown import _DEFINITION_RE, link_view

_QUOTED_START = re.compile(r"""^('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")


def _lines(text: str) -> list[str]:
    """The lines of ``text``; a leading UTF-8 BOM is not part of the first (the loader accepts it).

    Only CR LF, CR and LF end a line, as in an editor: ``str.splitlines`` also splits at U+2028, a form feed
    and the other separators it knows, which would put every later finding on a wrong line."""
    return re.split(r"\r\n|\r|\n", text.removeprefix("\ufeff"))


def _frontmatter_end(lines: list[str]) -> Optional[int]:
    """The 0-based index of the line that closes the frontmatter, or None when there is none."""
    if not lines or lines[0].strip() != "---":
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip() == "---":
            return index
    return None


def key_line(text: str, key: str) -> Optional[int]:
    """The 1-based line of the top-level frontmatter ``key`` in ``text`` (written bare or quoted), or None."""
    lines = _lines(text)
    end = _frontmatter_end(lines)
    if end is None:
        return None
    first = next((l for l in lines[1:end] if l.strip() and not l.lstrip().startswith("#")), "")
    indent = re.escape(first[: len(first) - len(first.lstrip())])  # a block indented as a whole is still top level
    written = re.compile(rf"""^{indent}(?:{re.escape(key)}|"{re.escape(key)}"|'{re.escape(key)}')\s*:""")
    for number in range(2, end + 1):
        if written.match(lines[number - 1]):
            return number
    return None


def text_line(text: str, *needles: "str | tuple[str, ...]") -> Optional[int]:
    """The 1-based line after the frontmatter of the first match, or None.

    The arguments are tried in order and the first that is found wins; an argument that is a tuple is one
    group, whose earliest line counts (so ``]: x`` above ``(x)`` is the first occurrence of the same target).
    """
    return view_line(body_view(text), *needles)


def view_line(view: list[tuple[int, str]], *needles: "str | tuple[str, ...]") -> Optional[int]:
    """Find the first matching source line in an already filtered Markdown body."""
    for group in needles:
        group = (group,) if isinstance(group, str) else group
        for number, line in view:
            if number and any(needle in line for needle in group):
                return number
    return None


def body_view(text: str) -> list[tuple[int, str]]:
    """The body lines the check reads (:func:`link_view`: no code block, no raw HTML, no quote markers), each with its
    1-based line in ``text``, or 0 for the blank line the view puts where a block or a quote ends."""
    return list(_body_view(text))


@lru_cache(maxsize=1)  # mutation-ok[bump-int]: the size bounds the cache, it changes no view
def _body_view(text: str) -> tuple[tuple[int, str], ...]:
    """:func:`body_view`, kept for the next finding of the same text: each one looks up its line."""
    lines = _lines(text)
    end = _frontmatter_end(lines)
    first = 0 if end is None else end + 1
    numbers: list[int] = []  # the file line of each piece ``str.splitlines`` makes of the body
    for number, line in enumerate(lines[first:], start=first + 1):
        numbers += [number] * len((line + "\n").splitlines())
    return tuple((numbers[index] if index >= 0 else 0, line) for index, line in link_view("\n".join(lines[first:])))


def link_line(text: str, raw: str) -> Optional[int]:
    """The 1-based line after the frontmatter of the first link whose destination is exactly ``raw``, or None.

    An inline ``(raw)``, ``( raw )``, ``(raw "title")`` or ``(<raw>)`` and a reference ``]: raw`` all count, but
    a destination that only starts with ``raw`` (``]: raw.bak``) does not. Only the lines the check reads are
    searched (:func:`body_view`): code blocks and raw HTML are skipped and blockquote markers are dropped (a link does not continue into or out of a
    quote). The destination may be on the line after its opener, never past a blank line (the destination's line is
    returned), and an inline link counts only when its ``)`` comes before the paragraph ends, as the check reads it;
    a line that merely contains ``raw`` is the fallback when no link form matches.
    """
    view = body_view(text)
    body = "\n".join(line for _, line in view)
    word = re.escape(raw)
    gap = r"[ \t]*(?:\n[ \t]*)?"  # spaces, and at most one line break: a blank line ends the paragraph
    # an inline link counts only when its ")" follows (after an optional title) before the paragraph ends
    closes = rf"""(?={gap}(?:(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)){gap})?\))"""
    form = re.compile(
        rf"\]\({gap}(?:<(?P<a>{word})>|(?P<b>{word})(?=[\s)]|$)){closes}"
        rf"|^ {{0,3}}\[[^\]]*\]:{gap}(?:<(?P<c>{word})>|(?P<d>{word})(?=\s|$))",
        re.MULTILINE,
    )  # inside <...> only ">" ends it; the destination may sit on a line after its opener
    starts: set[int] | None = None  # the offsets of the definitions the check reads, found once when needed
    for found in form.finditer(body):
        start = next(found.start(g) for g in "abcd" if found.group(g) is not None)
        if found.group("a") is None and found.group("b") is None:
            starts = _definition_starts(body) if starts is None else starts
            if found.start() in starts:
                return view[body.count("\n", 0, start)][0]
            continue  # a definition cannot interrupt a paragraph: that line is prose, as the check reads it
        return view[body.count("\n", 0, start)][0]
    return text_line(text, raw)


_BLOCK_BEFORE = re.compile(r"[ \t]*|[ ]{0,3}(?:#{1,6}(?:[ \t].*)?|(?:=+|-+|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})[ \t]*|<!--.*-->.*)")


def _definition_starts(body: str) -> set[int]:
    """The offsets of the reference definitions a reader sees: a run of them (each may span lines) at the start of
    the body or after a blank line, a heading, a rule or setext underline, or a closed HTML comment. A run under
    prose is prose."""
    starts: set[int] = set()
    pos, block_start = 0, True
    while pos < len(body):
        if block_start and (m := _DEFINITION_RE.match(body, pos)) and m.end() > pos:
            starts.add(pos)
            pos = m.end()
            continue
        eol = body.find("\n", pos)
        end = len(body) if eol == -1 else eol
        block_start = _BLOCK_BEFORE.fullmatch(body, pos, end) is not None
        pos = end + 1
    return starts


def written_path(message: str) -> str:
    """The path a ``path-missing`` message names: the Python string literal its message opens with."""
    match = _QUOTED_START.match(message)
    return str(ast.literal_eval(match.group(1))) if match else message


def path_needles(message: str) -> tuple[str, ...]:
    """What to look for in ``SKILL.md`` for a ``path-missing`` message, best first: the code span the path was in
    (``(in '...')``, as written, so ``my\\ tool.py`` is found), then the path alone."""
    path = written_path(message)
    rest = message[len(repr(path)):] if message.startswith(repr(path)) else ""
    span = _QUOTED_START.match(rest.removeprefix(" (in ")) if rest.startswith(" (in ") else None
    written = str(ast.literal_eval(span.group(1))) if span else path
    return (f"`{written}`", written, path.replace(" ", "\\ "), path)
