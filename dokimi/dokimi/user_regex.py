# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Compile a regex a user wrote, with every refusal as a ``ValueError``.

``re.compile`` refuses a pattern in three ways: ``re.error`` for a bad pattern, ``OverflowError`` for a repeat
count that does not fit (``a{999999999999}``) and ``RecursionError`` for groups nested too deep. None of the three
is a ``ValueError``; the loaders caught only ``re.error``, so the other two escaped as a traceback.
"""

from __future__ import annotations

import re


def compile_user_regex(text: str) -> re.Pattern[str]:
    """``re.compile(text)``, with each of the three refusals raised as a ``ValueError`` carrying its message."""
    try:
        return re.compile(text)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ValueError(str(exc)) from exc
