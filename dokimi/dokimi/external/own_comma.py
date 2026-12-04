# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Whether the comma that ends a word of an install command is its own (#1298)."""

from __future__ import annotations

import re


def own_comma(rest: str, word: str, n: int) -> bool:
    """Whether the ``n``-th occurrence (from 0) of the token ``word``, which ends in a comma, is written quoted or
    with the comma escaped: that comma is part of the word, where an unquoted one ends a sentence."""
    rest = re.sub(r"\\\r?\n", " ", rest)
    stem = re.escape(word[:-1])
    found = re.findall(rf"(?<!\S)(?:'{stem},'|\"{stem},\"|{stem}\\,|{re.escape(word)})(?!\S)", rest)
    return n < len(found) and found[n] != word
