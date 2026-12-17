# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Coverage scoring heuristic for markdown docs."""

from __future__ import annotations

import re

from dokimi import markdown_blocks

HEADING_RE = re.compile(r"#{1,6}(?:\s|$)")


def fenced_lines(lines: list[str]) -> tuple[list[bool], int]:
    """Mark each line that belongs to a fenced block, fences included.

    Returns the marks and the number of closed blocks. The blocks are those of
    CommonMark (:func:`dokimi.markdown_blocks.read_fences`), in block quotes, list
    items and mkdocs admonitions and tabs too. A block that no closing fence ends
    is marked but not counted. ``lines`` hold no ``\\r`` or ``\\n``
    (:func:`dokimi.markdown_blocks.lines`).
    """
    fences = markdown_blocks.read_fences("\n".join(lines))
    fenced = markdown_blocks.fenced_lines(fences)
    return [k in fenced for k in range(len(lines))], sum(fence.closed for fence in fences)


def _count_headings_and_blocks(text: str) -> tuple[int, int]:
    """Count headings outside code and closed fenced blocks.

    A ``#`` line inside a fence is a code comment, not a heading.
    """
    lines = re.split(r"\r\n|\r|\n", text)
    inside, blocks = fenced_lines(lines)
    headings = sum(1 for line, code in zip(lines, inside, strict=True) if not code and HEADING_RE.match(line))
    return headings, blocks


def score(text: str) -> float:
    """Return simple structure/body coverage score in [0, 1]."""
    if not text.strip():
        return 0.0
    headings, code_blocks = _count_headings_and_blocks(text)
    words = len(text.split())

    heading_signal = min(headings / 6.0, 1.0)
    code_signal = min(code_blocks / 3.0, 1.0)
    body_signal = min(words / 500.0, 1.0)

    return round(0.4 * heading_signal + 0.3 * code_signal + 0.3 * body_signal, 4)
