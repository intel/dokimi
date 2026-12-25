# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where the prose of a guidance file says dependency, for the ``dependency`` claim of a code span (#2089), contract §8."""

from __future__ import annotations

import re

from .markdown_masks import masked

_SPAN = re.compile(r"`+[^`]*`+")  # :func:`masked` has blanked each code span a single backtick does not delimit
_LINK = re.compile(r"\]\([^()]*(?:\([^()]*\)[^()]*)*\)|\]\[[^][]*\]")  # a destination and its title, or a reference label
_FILE = re.compile(r"/|\.\w")  # in a word: a path or a file name
_SAYS = re.compile(r"(?<!\w)(?:deps?|dependenc(?:y|ies)|require[ds]?|requirements?)(?!\w)", re.IGNORECASE)


def lines_of(text: str) -> list[str]:
    """The lines of a guidance file with code blocks, long code spans, autolinks and raw HTML blanked, as the scan numbers them."""
    return re.split(r"\r\n|\r|\n", masked(text))


def _prose(line: str) -> str:
    """``line`` without its code spans, link destinations and the words that are paths or file names."""
    shown = _LINK.sub("] ", _SPAN.sub(" ", line))
    return " ".join(word for word in shown.split() if not _FILE.search(word))


def says(line: str) -> bool:
    """Whether the prose of ``line``, one of :func:`lines_of`, holds a dependency word."""
    return _SAYS.search(_prose(line)) is not None
