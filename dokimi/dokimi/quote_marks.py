# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Block-quote markers of a Markdown line (#1672): up to three spaces (a tab is already four columns), ``>``, one optional space or tab."""

from __future__ import annotations

import re

QUOTE_MARK = re.compile(r" {0,3}>[ \t]?")


def strip_quote_marks(line: str, depth: int | None = None) -> tuple[str, int]:
    """``line`` without its first ``depth`` block-quote markers (all of them when ``depth`` is None), and how many it lost."""
    count = 0
    while depth is None or count < depth:
        mark = QUOTE_MARK.match(line)
        if not mark:
            break
        line = line[mark.end():]
        count += 1
    return line, count
