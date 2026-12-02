# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reading the tokens a reach answer reports, miscopies included (no LLM)."""

from __future__ import annotations

import re

TOKEN_RE = re.compile(r"\bRC[0-9A-F]{6}\b")
# A token as a model may miscopy it: a space or dash after RC, characters dropped or swapped.
# Haiku's lead-in had 10 words; a longer ':' line is an explanation or a refusal, so it counts.
LEAD_IN_WORDS = 12
NEAR_TOKEN_RE = re.compile(r"\bRC[ -]?([0-9A-Fa-f]{3,8})\b")
def _edits(a: str, b: str) -> int:
    """Levenshtein distance with adjacent swaps counted as one edit."""
    rows = [list(range(len(b) + 1))] + [[i] + [0] * len(b) for i in range(1, len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[-1][-1]


def answer_tokens(answer: str, known: set[str]) -> tuple[set[str], dict[str, str]]:
    """The tokens an answer reports: exact ones, and miscopies of a known token.

    A miscopy (``RC FD1CA3``, ``RC3E71A`` for ``RCB3E71A``, ``RC1CA3``) is recovered when exactly one
    known token, not already reported exactly, is within two edits of it (a dropped head of up to two
    characters is). Tokens are random, so that match is unambiguous; anything else stays unknown.
    Returns (exact | recovered tokens, {recovered token: what the answer said})."""
    exact = set(TOKEN_RE.findall(answer))
    open_ = sorted(known - exact)
    recovered: dict[str, str] = {}
    for m in NEAR_TOKEN_RE.finditer(answer):
        seen, hexpart = m.group(0), m.group(1).upper()
        if "RC" + hexpart in exact & known:
            continue
        hits = [t for t in open_ if t not in recovered and _edits(hexpart, t[2:]) <= 2]
        if len(hits) == 1:
            recovered[hits[0]] = seen
    return exact | set(recovered), recovered

def _prose(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z]{2,}", TOKEN_RE.sub(" ", text))
    return [w for w in words if w != "NONE"]


def prose_words(answer: str) -> int:
    """Words in the answer besides tokens and NONE, not counting a first non-empty line
    of at most LEAD_IN_WORDS words that ends in ':' when a later line holds a token (a
    lead-in such as "Tokens found:"). A long tail usually means the model explained or
    refused instead of listing, so its not_loaded cells are suspect."""
    lines = [line for line in answer.splitlines() if line.strip()]
    if (lines and lines[0].rstrip().endswith(":") and len(_prose(lines[0])) <= LEAD_IN_WORDS
            and any(TOKEN_RE.search(line) for line in lines[1:])):
        answer = "\n".join(lines[1:])
    return len(_prose(answer))

