# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The text a Markdown link destination stands for, as CommonMark decodes it: its backslash escapes and character references.

``https\\://x``, ``https&#58;//x``, ``https&#x3A;//x`` and ``https&colon;//x`` are all ``https://x``. A percent escape
(``https%3A//x``) is no Markdown escape and stays as written: a URL reader decodes it, CommonMark does not (#2278).
"""

from __future__ import annotations

import re
from html.entities import html5

from markdown_it.common.utils import isValidEntityCode

# A backslash escape of ASCII punctuation or a character reference, in one pass so that "\&amp;" is the text "&amp;".
DECODE_RE = re.compile(r"\\([!-/:-@\[-`{-~])|&(#[xX][0-9a-fA-F]{1,6}|#[0-9]{1,7}|[A-Za-z][A-Za-z0-9]{1,31});")


def _decode(match: re.Match[str]) -> str:
    """The character of a backslash escape, or the text of a character reference (``&amp;`` is ``&``); an unknown
    name stays as written, and a number CommonMark takes for no character is U+FFFD."""
    if match.group(1):
        return match.group(1)
    text = match.group()
    if text[1] != "#":
        return html5.get(text[1:], text)
    code = int(text[3:-1], 16) if text[2] in "xX" else int(text[2:-1])
    # html.unescape drops such a number (`a&#1;b` would name the file `ab`) or reads it as Windows-1252 (`&#128;`)
    return chr(code) if isValidEntityCode(code) else "\ufffd"


def decoded(destination: str) -> str:
    """``destination`` with its backslash escapes and character references decoded."""
    return DECODE_RE.sub(_decode, destination)
