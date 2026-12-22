# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The alternatives a ``{a,b}`` brace spells in a path: ``src/a.{h,cpp}`` is ``src/a.h`` and ``src/a.cpp``."""

from __future__ import annotations

import itertools

MAX_ALTERNATIVES = 16  # in total; a path with more is not expanded
MAX_DEPTH = 32  # braces inside braces; a path nested deeper is not expanded


class _TooMany(Exception):
    """More alternatives, or a deeper nesting, than a path is read with."""


class _TooDeep(_TooMany):
    """Braces nested deeper than :data:`MAX_DEPTH`."""


def pairs(text: str) -> dict[int, int]:
    """The index of each ``{`` that a ``}`` closes, to that ``}``; a brace with no partner is a plain character."""
    open_at: list[int] = []
    closed: dict[int, int] = {}
    for i, c in enumerate(text):
        if c == "{":
            open_at.append(i)
        elif c == "}" and open_at:
            closed[open_at.pop()] = i
    return closed


def expand(path: str, limit: int = MAX_ALTERNATIVES) -> list[str] | None:
    """The alternatives ``path`` spells with its comma braces (left to right, nested ones in place), or ``None``.

    ``None`` when ``path`` has no comma brace, or would have more than ``limit`` alternatives (:data:`MAX_ALTERNATIVES`
    by default).
    """
    closed = pairs(path)
    try:
        alts, has_comma = _sequence(path, closed, 0, len(path), 0, limit)
    except _TooMany:
        return None
    return list(dict.fromkeys(alts)) if has_comma else None


def over_cap(path: str) -> bool:
    """Whether ``path`` has a comma brace that would spell more than :data:`MAX_ALTERNATIVES` alternatives."""
    try:
        _sequence(path, pairs(path), 0, len(path), 0)
    except _TooMany:
        return True
    return False


def too_deep(path: str) -> bool:
    """Whether ``path`` nests matched braces deeper than :data:`MAX_DEPTH`, however many alternatives it spells."""
    depth = 0  # mutation-ok[bump-int]: max() with len(ends) >= 1 replaces the start whenever a brace exists, and 1 is not above the cap
    ends: list[int] = []  # the closing index of each brace open at this point
    closed = pairs(path)
    for i in range(len(path)):
        while ends and ends[-1] < i:
            ends.pop()
        if i in closed:
            ends.append(closed[i])
            depth = max(depth, len(ends))
    return depth > MAX_DEPTH


def _sequence(text: str, closed: dict[int, int], lo: int, hi: int, depth: int,
              limit: int = MAX_ALTERNATIVES) -> tuple[list[str], bool]:
    """The alternatives of ``text[lo:hi]``, and whether a brace in it has a comma; the count is checked before a string is built."""
    if depth > MAX_DEPTH:
        raise _TooDeep
    parts: list[list[str]] = []  # a literal run, or the options of a brace, in order; joined once at the end
    count, has_comma, i, run = 1, False, lo, lo
    while i < hi:
        if i not in closed:
            i += 1
            continue
        end = closed[i]
        options, comma = _group(text, closed, i + 1, end, depth, limit)
        count *= len(options)
        if count > limit:
            raise _TooMany
        parts += [[text[run:i]], options]
        has_comma, i = has_comma or comma, end + 1
        run = i
    parts.append([text[run:hi]])
    return ["".join(p) for p in itertools.product(*parts)], has_comma


def _group(text: str, closed: dict[int, int], lo: int, hi: int, depth: int, limit: int) -> tuple[list[str], bool]:
    """The options of the brace around ``text[lo:hi]``: one per top-level comma, or the braced text as it is with none."""
    cuts, i = [lo - 1], lo
    while i < hi:
        if text[i] == ",":
            cuts.append(i)
            if len(cuts) > limit:
                raise _TooMany
        i = closed[i] + 1 if i in closed else i + 1
    if len(cuts) == 1:
        inner, comma = _sequence(text, closed, lo, hi, depth + 1, limit)
        return [f"{{{x}}}" for x in inner], comma
    cuts.append(hi)
    options: list[str] = []
    for a, b in zip(cuts, cuts[1:], strict=False):
        options += _sequence(text, closed, a + 1, b, depth + 1, limit)[0]
        if len(options) > limit:
            raise _TooMany
    return options, True
