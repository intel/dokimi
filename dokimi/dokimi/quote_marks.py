# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Block-quote markers of a Markdown line (#1672): up to three spaces (a tab is already four columns), ``>``, one optional space or tab."""

from __future__ import annotations

import re

QUOTE_MARK = re.compile(r" {0,3}>[ \t]?")


def strip_quote_marks(line: str, depth: int | None = None) -> tuple[str, int]:
    """``line`` without its first ``depth`` block-quote markers (all of them when ``depth`` is None), and how many it lost."""
    count = start = 0
    while depth is None or count < depth:
        mark = QUOTE_MARK.match(line, start)
        if not mark:
            break
        start = mark.end()
        count += 1
    return line[start:], count


def code_indented(line: str, depth: int) -> bool:
    """Whether the text after the first ``depth`` quote markers of ``line`` is indented four columns, tab stops of 4."""
    rest, _ = strip_quote_marks(line.expandtabs(4), depth)
    return rest.startswith("    ")
