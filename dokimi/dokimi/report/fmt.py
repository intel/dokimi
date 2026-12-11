# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The cells of the Markdown reports: one formatter per kind of number, and :func:`cell` for any other value.

Each number formatter prints ``missing`` (an em dash unless the renderer passes its own mark) for a value
that is not a number, so a missing measurement never reads as a zero; a bool is not a number here
(:func:`is_number`). :func:`plain` prints any stored value but ``None``; :func:`verdict` and :func:`ci` say
what they print for ``None``.
"""

from __future__ import annotations

import re
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline, backtick

from dokimi.eval.sign_flip import fmt_delta, fmt_small
from dokimi.measure import is_number

DASH = "—"
_PIPE_WITH_BACKSLASHES = re.compile(r"(?<!\\)(\\*)\|")


def _mark_code_span(state: StateInline, silent: bool) -> bool:
    start, first_token = state.pos, len(state.tokens)
    matched = backtick(state, silent)
    if len(state.tokens) > first_token and state.tokens[-1].type == "code_inline":
        state.tokens[-1].meta["report_code_span"] = (start, state.pos)
    return matched


_CELL_PARSER = MarkdownIt("commonmark")
_CELL_PARSER.inline.ruler.at("backticks", _mark_code_span)


def _escape_pipes_in_text(text: str) -> str:
    # Escape existing backslashes before a pipe so the pipe's escape survives.
    return _PIPE_WITH_BACKSLASHES.sub(lambda match: match[1] * 2 + r"\|", text)


def cell(value: Any) -> str:
    """Keep pipes and line breaks inside one Markdown table cell."""
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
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
    the backslashes of the span stay literal, as in :func:`cell`."""
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text.replace('|', chr(92) + '|')}{pad}{fence}"


def fixed(value: Any, digits: int = 1, *, missing: str = DASH) -> str:
    """``value`` at ``digits`` decimals."""
    return f"{value:.{digits}f}" if is_number(value) else missing


def signed(value: Any, digits: int = 1, *, missing: str = DASH) -> str:
    """``value`` at ``digits`` decimals with its sign, ``+`` included."""
    return f"{value:+.{digits}f}" if is_number(value) else missing


def percent(value: Any, digits: int = 0, *, missing: str = DASH) -> str:
    """A rate as a percentage: 0.125 is ``12%`` at 0 digits and ``12.5%`` at 1."""
    return f"{value * 100:.{digits}f}%" if is_number(value) else missing


def points(value: Any, digits: int = 2, *, missing: str = DASH) -> str:
    """A difference of two rates in percentage points with its sign: 0.5 is ``+50.00 pp``."""
    return f"{value * 100:+.{digits}f} pp" if is_number(value) else missing


def plain(value: Any, digits: int | None = None, *, missing: str = DASH) -> str:
    """``value`` as stored, a float at ``digits`` decimals when given; ``missing`` only for ``None``."""
    if value is None:
        return missing
    return f"{value:.{digits}f}" if digits is not None and isinstance(value, float) else str(value)


def usd(value: Any, *, missing: str = DASH) -> str:
    """A cost at 4 decimals; a real cost under $0.00005 is ``<$0.0001``, not ``$0.0000``."""
    if not is_number(value):
        return missing
    return "<$0.0001" if 0 < value < 0.00005 else f"${value:.4f}"


def usd_delta(value: Any, *, missing: str = DASH) -> str:
    """A cost difference at 4 decimals with its sign: ``$+0.0012``."""
    return f"${value:+.4f}" if is_number(value) else missing


def p_value(p: Any, *, missing: str = DASH) -> str:
    """A p-value at 4 decimals, ``<0.0001`` below that; ``missing`` means no test ran, which is not ``p = 1``."""
    if not is_number(p):
        return missing
    return "<0.0001" if p < 0.0001 else f"{p:.4f}"


def verdict(significant: Any) -> str:
    """A significance verdict, ``—`` for ``None``: no p, or too few changed pairs for any p to reach 0.05.

    Printing ``no`` there would assert the absence of an effect on the strength of absent evidence.
    """
    if significant is None:
        return DASH
    return "yes" if significant else "no"


def delta(value: Any, *, missing: str = DASH) -> str:
    """A mean delta at one decimal, ``+`` when positive; a value that would read 0.0 keeps 2 significant digits."""
    return fmt_delta(value) if is_number(value) else missing


def ci_end(value: Any, *, missing: str = DASH) -> str:
    """A CI end, or the estimate beside the CI, at one decimal with its sign; a non-zero value that would print
    as 0.0 gets 2 significant digits, so it keeps its side of 0. The stored estimate lies inside its stored ends,
    so the printed one lies inside the printed interval (0.04 in [+0.04, +0.04])."""
    if not is_number(value):
        return missing
    text = f"{value:+.1f}"
    return fmt_small(value) if value and float(text) == 0 else text


def ci(lo: Any, hi: Any) -> str:
    """``[lo, hi]`` by :func:`ci_end`, an open end (``None``) as ``-inf`` / ``+inf``."""
    return f"[{'-inf' if lo is None else ci_end(lo)}, {'+inf' if hi is None else ci_end(hi)}]"
