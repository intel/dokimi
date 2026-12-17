# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The identifier claim of a code span, and the two names a ``NPY_INT32/64`` span stands for (contract §8)."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import braces
from .identifiers import is_identifier

if TYPE_CHECKING:
    from .core import Scan

# Names of naming conventions: guidance mentions them, code never needs to.
CONVENTION_WORDS = frozenset({"CamelCase", "camelCase", "PascalCase", "snake_case", "kebab_case",
                              "SCREAMING_SNAKE_CASE", "UPPER_CASE", "UPPER_SNAKE_CASE", "lower_case"})
_ALLCAPS = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")


def call_head(span: str) -> str:
    """``name`` of a span ``name(...)`` whose first ``(`` closes at the last character (a parenthesis in a quoted string does not count); else ``span``. Whether ``name`` is an identifier is left to the caller."""
    cut = span.find("(")
    if cut < 1:
        return span
    depth = 0
    quote = ""
    skip = False
    for i, ch in enumerate(span[cut:], cut):
        if skip:
            skip = False
        elif quote:
            skip = ch == "\\"
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        else:
            depth += (ch == "(") - (ch == ")")
            if depth == 0:
                return span[:cut] if i == len(span) - 1 else span
    return span


def identifier_verdict(scan: Scan, name: str, tok: str) -> tuple[str, str]:
    """(status, why) of the token ``tok`` of ``name``: ``ok`` when a tracked non-doc file has it (``ok_comment`` when only in
    a comment, #1863), else ``unresolved`` (``name`` ALL_CAPS) or ``fail``."""
    if tok in scan.words():
        if place := scan.corpus().in_comment.get(tok):
            return "ok_comment", f"`{tok}` found only in a comment, {place[0]}:{place[1]}"
        return "ok", f"`{tok}` found in tracked non-doc files"
    if _ALLCAPS.match(name):  # often an environment variable read by a tool, not by this code
        return "unresolved", f"`{tok}` not in tracked non-doc files; it may be read outside this tree"
    return "fail", f"`{tok}` not found in tracked non-doc files"


def check_identifier(scan: Scan, file: str, line: int, span: str, ctx: str) -> None:
    """The claim of ``span`` if it is an identifier: ``ok`` when a tracked non-doc file has it, else ``unresolved`` (ALL_CAPS) or ``fail``.

    A call ``name(...)`` is the claim of ``name`` (``call_head``)."""
    span = call_head(span)
    if is_identifier(span) and span not in CONVENTION_WORDS:
        scan.add(file, line, "identifier", span, *_scoped_verdict(scan, span), ctx)


def check_suffix_pair(scan: Scan, is_dir: Callable[[str], bool], bases: list[str], file: str, line: int, span: str,
                      ctx: str) -> bool:
    """Read ``NPY_INT32/64`` as the two names ``NPY_INT32`` and ``NPY_INT64``, each judged alone, unless ``NPY_INT32``
    is a directory at one of ``bases`` (``lib32/64``): then it is a path and nothing is claimed here."""
    names = braces.suffix_pair(span)
    if names is None or any(is_dir(posixpath.join(b, names[0])) for b in bases):
        return False
    for name in names:
        check_identifier(scan, file, line, name, ctx)
    return True


def _scoped_verdict(scan: Scan, span: str) -> tuple[str, str]:
    """:func:`identifier_verdict` of the last segment of ``span``, but ``unresolved`` for a ``fail`` of an ``a::b`` name
    whose first segment no tracked C or C++ file declares a namespace: likely a name of another library (#2106)."""
    status, why = identifier_verdict(scan, span, span.split("::")[-1])
    head = span.split("::")[0]
    if status == "fail" and "::" in span and head not in scan.corpus().namespaces:
        return "unresolved", (f"{why}; `{head}` is no namespace the tracked C/C++ files declare, so it is likely a name of "
                              "another library")
    return status, why
