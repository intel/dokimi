# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One Markdown table cell: :func:`cell` for any value and :func:`code_cell` for a value as a code span.

Every table writer of the package sends its values through these two, so a pipe, a line break (``\\n``,
``\\r`` or ``\\r\\n``, each of which ends a line in CommonMark) or a backtick cannot split a row. They live in the
foundation layer so a writer of any layer may import them; ``dokimi.report.fmt`` re-exports both.
"""

from __future__ import annotations

import re
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline, backtick

_PIPE_WITH_BACKSLASHES = re.compile(r"(?<!\\)(\\*)\|")
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def _mark_code_span(state: StateInline, silent: bool) -> bool:
    start, first_token = state.pos, len(state.tokens)
    matched = backtick(state, silent)
    # mutation-ok[drop-clause]: an unmatched backtick is a text token of that one character, which the escape leaves as it is
    if len(state.tokens) > first_token and state.tokens[-1].type == "code_inline":
        state.tokens[-1].meta["report_code_span"] = (start, state.pos)
    return matched


_CELL_PARSER = MarkdownIt("commonmark")
_CELL_PARSER.inline.ruler.at("backticks", _mark_code_span)


def _escape_pipes_in_text(text: str) -> str:
    # Escape existing backslashes before a pipe so the pipe's escape survives.
    return _PIPE_WITH_BACKSLASHES.sub(lambda match: match[1] * 2 + r"\|", text)


def cell(value: Any, *, line_break: str = " ", entities: bool = False) -> str:
    """Keep pipes and line breaks inside one Markdown table cell.

    Each line break (``\\n``, ``\\r`` or ``\\r\\n``) is written as ``line_break``, a space unless a writer
    asks for ``<br>``. ``entities`` writes ``<`` and ``>`` as ``&lt;`` and ``&gt;``, so a value cannot open HTML.
    """
    text = str(value)
    if entities:
        text = text.replace("<", "&lt;").replace(">", "&gt;")
    text = _LINE_BREAK.sub(line_break, text)
    # mutation-ok[drop-clause,swap-boolop]: a fast path only; the walk over the spans gives the same text without a backtick or a `\|`
    if "`" not in text or r"\|" not in text:
        return _escape_pipes_in_text(text)

    parts: list[str] = []
    last = 0
    for token in _CELL_PARSER.inline.parse(text, _CELL_PARSER, {}, []):
        span = token.meta.get("report_code_span")
        if span is None:
            continue
        start, end = span
        parts.append(_escape_pipes_in_text(text[last:start]))
        # A code span interprets its backslashes literally after the table escape.
        parts.append(text[start:end].replace("|", r"\|"))
        last = end
    parts.append(_escape_pipes_in_text(text[last:]))
    return "".join(parts)


def code_cell(value: Any) -> str:
    """A value as a Markdown code span for a table cell, backticks included. The fence is one backtick longer than
    the longest backtick run in the value, so a backtick in the value stays inside the span; a value that starts or
    ends with a backtick gets a space inside each fence. A line break is a space; a pipe gets the table escape, and
    the backslashes of the span stay literal, as in :func:`cell`. An empty value is the empty string: two backticks in
    a row are not an empty code span, they read as two literal backticks, so an empty cell stands for the empty value.
    A value of white space only keeps its span (``" "`` is ``` ` ` ```)."""
    text = _LINE_BREAK.sub(" ", str(value))
    if not text:
        return ""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text.replace('|', chr(92) + '|')}{pad}{fence}"
