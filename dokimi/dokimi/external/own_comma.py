# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Whether the comma that ends a word of an install command is its own (#1298)."""

from __future__ import annotations

import re


def _shell_words(rest: str) -> list[tuple[str, bool]]:
    """``(word, its last character was quoted or escaped)`` for each whitespace-separated shell word of ``rest``."""
    words: list[tuple[str, bool]] = []
    cur: list[str] = []
    quoted_last = started = False
    quote = ""
    i = 0
    while i < len(rest):
        c = rest[i]
        if quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"' and rest[i + 1 : i + 2] in ('"', "\\"):  # as shlex: other letters keep it
                i += 1
                cur.append(rest[i])
                quoted_last = True
            else:
                cur.append(c)
                quoted_last = True
        elif c in "'\"":
            quote = c
            started = True
            quoted_last = False
        elif c == "\\" and i + 1 < len(rest):
            i += 1
            cur.append(rest[i])
            quoted_last = started = True
        elif c.isspace():
            if started or cur:
                words.append(("".join(cur), quoted_last))
            cur, quoted_last, started = [], False, False
        else:
            cur.append(c)
            quoted_last = False
        i += 1
    if started or cur:
        words.append(("".join(cur), quoted_last))
    return words


def own_comma(rest: str, word: str, n: int) -> bool:
    """Whether the ``n``-th occurrence (from 0) of the token ``word``, which ends in a comma, has that comma quoted
    or escaped, in whole or in part of the shell word: that comma is part of the word, where an unquoted one ends
    a sentence."""
    found = [quoted for w, quoted in _shell_words(re.sub(r"\\\r?\n", " ", rest)) if w == word]
    return n < len(found) and found[n]
