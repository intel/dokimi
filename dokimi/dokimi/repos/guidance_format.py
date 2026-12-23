# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Guidance rendered in another format: the ``guidance:format=<fmt>`` arm (contract §3, step 5).

``xml`` wraps a guidance file in a ``<guidance>`` element and turns each ATX heading into a
``<section level=".." title="..">`` element, closed before the next heading of its level or
above. No other line changes, and :func:`restore` undoes the wrapping exactly. :func:`to_format`
refuses a file whose rendering does not restore to it (a body line that looks like one of the
tags, a heading the restore could not rebuild), so the arm never measures altered content.
The headings are those :func:`dokimi.markdown_blocks.read` finds, as CommonMark reads them: a ``#`` line inside a
code block or an HTML block (an HTML comment, ``<div>`` and the other start conditions) is body text. A leading YAML
front matter block (``---`` to ``---``) stays verbatim above ``<guidance>``, where the harness that reads it still
finds it.
"""

from __future__ import annotations

import bisect
import re

from dokimi import markdown_blocks

#: The formats of ``guidance:format=<fmt>``. Markdown is ``guidance:raw``, not a format of its own.
FORMATS = ("xml",)

_ROOT, _ROOT_CLOSE, _CLOSE = "<guidance>", "</guidance>", "</section>"
_HEADING = re.compile(r"^(#{1,6}) (\S[^\r]*)$")  # canonical only: one space, no CR; anything else is body text
_LINE_END = re.compile(r"\r\n|\r|\n")  # the line ends of the block reader
_OPEN = re.compile(r'^<section level="([1-6])" title="([^"]*)">$')
_FRONT = "---"  # the delimiter of a YAML front matter block, which stays verbatim above the root element
_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}
_UNESCAPES = {v: k for k, v in _ESCAPES.items()}


class FormatError(ValueError):
    """A guidance file that cannot be rendered in the format, or a rendering that would not restore."""


def to_format(text: str, fmt: str) -> str:
    """``text`` (Markdown) rendered as ``fmt``; raises :class:`FormatError` unless :func:`restore` gives ``text``."""
    if fmt not in FORMATS:
        raise FormatError(f"unknown guidance format {fmt!r} (known: {', '.join(FORMATS)})")
    rendered = _render_xml(text)
    if restore(rendered) != text:
        raise FormatError(f"the {fmt} rendering would not restore to the file (a line of it looks like a tag)")
    return rendered


def restore(rendered: str) -> str:
    """The Markdown a rendering came from: the wrapper lines removed, each section tag back to its heading."""
    lines = rendered.split("\n")
    end = _front_matter_end(lines)
    head, body = lines[:end + 1], lines[end + 1:]
    if len(body) < 2 or body[0] != _ROOT or body[-1] != _ROOT_CLOSE:
        raise FormatError("not a guidance rendering: the root element is missing")
    out = []
    for line in body[1:-1]:
        if line == _CLOSE:
            continue
        match = _OPEN.match(line)
        out.append(f"{'#' * int(match.group(1))} {_unescape(match.group(2))}" if match else line)
    return "\n".join(head + out)


def _heading_lines(body: list[str]) -> set[int]:
    """The indices into ``body`` (lines split at LF) of the lines where a heading of :func:`dokimi.markdown_blocks.read`
    starts. The block reader also ends a line at a lone CR; a line that holds one is no canonical heading anyway."""
    text = "\n".join(body)
    # mutation-ok[bump-int]: a heading on line 0 means no LF at offset 0, so counting from 0 or 1 gives the same line
    starts = [0, *(m.end() for m in _LINE_END.finditer(text))]
    feeds = [m.start() for m in re.finditer("\n", text)]
    return {bisect.bisect_left(feeds, starts[h.start]) for h in markdown_blocks.read(text).headings}


def _front_matter_end(lines: list[str]) -> int:
    """The index of the line that closes a leading YAML front matter block (``---`` to ``---``), or -1 if none."""
    if lines and lines[0].rstrip("\r") == _FRONT:  # a CRLF file's delimiter keeps its CR in the lines, not in the match
        for index in range(1, len(lines)):
            if lines[index].rstrip("\r") == _FRONT:
                return index
    return -1


def _render_xml(text: str) -> str:
    lines = text.split("\n")
    end = _front_matter_end(lines)
    out = lines[:end + 1] + [_ROOT]  # the front matter stays verbatim above the root, where its reader finds it
    body = lines[end + 1:]
    headings = _heading_lines(body)
    open_levels: list[int] = []
    for k, line in enumerate(body):
        heading = _HEADING.match(line) if k in headings else None  # a line of a code or HTML block is body text
        if heading is None:
            out.append(line)
            continue
        level = len(heading.group(1))
        while open_levels and open_levels[-1] >= level:
            out.append(_CLOSE)
            open_levels.pop()
        out.append(f'<section level="{level}" title="{_escape(heading.group(2))}">')
        open_levels.append(level)
    out.extend([_CLOSE] * len(open_levels))
    out.append(_ROOT_CLOSE)
    return "\n".join(out)


def _escape(title: str) -> str:
    return re.sub(r'[&<>"]', lambda m: _ESCAPES[m.group()], title)


def _unescape(title: str) -> str:
    return re.sub(r"&(?:amp|lt|gt|quot);", lambda m: _UNESCAPES[m.group()], title)
