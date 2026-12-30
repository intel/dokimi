# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The identifier claim of a code span, and the two names a ``NPY_INT32/64`` span stands for (contract §8)."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from . import braces, declined
from .identifiers import is_identifier

if TYPE_CHECKING:
    from .core import Scan

# Names of naming conventions: guidance mentions them, code never needs to.
CONVENTION_WORDS = frozenset({"CamelCase", "camelCase", "PascalCase", "snake_case", "kebab_case",
                              "SCREAMING_SNAKE_CASE", "UPPER_CASE", "UPPER_SNAKE_CASE", "lower_case"})
_ALLCAPS = re.compile(r"^_*[A-Z][A-Z0-9_]{3,}$")
SETTLER = "name_settler"  # the scan fact that settles a missing name by a file, a directory or a builtin (config.name_settler)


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
    a comment, #1863), else ``unresolved`` (``name`` ALL_CAPS) or ``fail``. A ``fail`` of an ``a::b`` name whose first
    segment no tracked C or C++ file declares a namespace is ``unresolved``: likely a name of another library (#2106)."""
    if tok in scan.corpus().every:
        if place := scan.corpus().in_comment.get(tok):
            return "ok_comment", f"`{tok}` found only in a comment, {place[0]}:{place[1]}"
        return "ok", f"`{tok}` found in tracked non-doc files"
    if _ALLCAPS.match(name):  # often an environment variable read by a tool, not by this code
        return "unresolved", f"`{tok}` not in tracked non-doc files; it may be read outside this tree"
    why = f"`{tok}` not found in tracked non-doc files"
    head = name.split("::")[0]
    if "::" in name and head not in scan.corpus().namespaces:
        return "unresolved", f"{why}; `{head}` is no namespace the tracked C/C++ files declare, so it is likely a name of another library"
    return "fail", why


def _brace_verdict(scan: Scan, span: str) -> tuple[str, str] | None:
    """(status, why) of a name with a comma brace (``run_{fast, slow}``), each alternative judged as a name alone (:func:`.braces.judge`).

    ``None`` when an alternative is no identifier or a word of :data:`CONVENTION_WORDS`, for a brace that is the whole
    span (``{foo_bar, baz_qux}``: a set or a destructuring in code) and past the cap of alternatives."""
    text = braces.without_blanks(span)
    alts = braces.expand(text)
    if not alts or braces.starred(text) == "*" or not all(is_identifier(a) and a not in CONVENTION_WORDS for a in alts):
        return None

    def verdict(name: str) -> tuple[str, str]:
        got = identifier_verdict(scan, name, name.split("::")[-1])
        settle = scan.cached(SETTLER)
        return got if got[0].startswith("ok") or settle is None else settle(name) or got

    return braces.judge(alts, verdict, scan.explanation)


def check_identifier(scan: Scan, file: str, line: int, span: str, ctx: str) -> None:
    """The claim of ``span`` if it is an identifier: ``ok`` when a tracked non-doc file has it, else ``unresolved`` (ALL_CAPS) or ``fail``.

    A call ``name(...)`` is the claim of ``name`` (``call_head``). A name with ``*`` wildcards (``time_*``) is a claim on the
    pattern, ``ok`` when a word of those files matches it. A name with a ``{a,b}`` brace is one claim (:func:`_brace_verdict`)."""
    span = call_head(span)
    if got := _brace_verdict(scan, span):
        scan.add(file, line, "identifier", span, *got, ctx)
        return
    if is_identifier(span) and span not in CONVENTION_WORDS:
        scan.add(file, line, "identifier", span, *identifier_verdict(scan, span, span.split("::")[-1]), ctx)
    elif _is_wildcard_name(span):
        scan.add(file, line, "identifier", span, *_wildcard_verdict(scan, span), ctx)


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _is_wildcard_name(span: str) -> bool:
    """``span`` is a name with ``*`` wildcards (``time_*``, ``NPY_*``, ``*_impl``): a word character beside each ``*``, no
    ``**``, and an identifier shape once each ``*`` is ``a`` or each is ``A`` (#2092). A lone leading ``*`` before a
    letter (``*app_name``) is a C pointer or a dereference, not a pattern, and a word character on both sides of a ``*``
    is a product (``batch_size*num_gpus``) unless the one before it is ``_`` (``get_*_name``)."""
    if "*" not in span or "**" in span:
        return False
    if span.count("*") == 1 and span[0] == "*" and span[1:2].isalpha():
        return False
    pieces = span.split("*")
    for left, right in zip(pieces, pieces[1:], strict=False):
        if not (left and _is_word_char(left[-1])) and not (right and _is_word_char(right[0])):
            return False
        if left and left[-1] != "_" and _is_word_char(left[-1]) and right and _is_word_char(right[0]):
            return False  # `batch_size*num_gpus`, `MAX_SIZE*2`: a product, not a pattern
    return is_identifier(span.replace("*", "a")) or is_identifier(span.replace("*", "A"))


def _wildcard_match(pieces: list[str], word: str) -> bool:
    """``word`` matches the pattern split at ``*`` into ``pieces``, each ``*`` standing for one or more characters.

    Each middle piece is found once, from the left, with ``str.find``: the leftmost place is never worse for a
    ``*``-only pattern, so nothing backtracks, as ``fnmatch``'s regex would."""
    first, last = pieces[0], pieces[-1]
    tail = len(word) - len(last)  # where the last piece starts
    if not word.startswith(first) or not word.endswith(last):
        return False
    pos = len(first) + 1
    for piece in pieces[1:-1]:
        at = word.find(piece, pos)
        if at == -1:
            return False
        pos = at + len(piece) + 1
    return pos <= tail


def first_wildcard_match(pattern: str, words: Collection[str]) -> str | None:
    """The first word of ``words`` in sorted order that the last ``::`` segment of ``pattern`` matches (corpus words
    split at ``::``, so a qualified pattern is judged by its last segment); a segment with no ``*`` is looked up whole."""
    last = pattern.split("::")[-1]
    pieces = last.split("*")
    if len(pieces) == 1:
        return last if last in words else None
    return min((w for w in words if _wildcard_match(pieces, w)), default=None)


def _wildcard_verdict(scan: Scan, pattern: str) -> tuple[str, str]:
    """(status, why) of a wildcard name: ``ok`` naming the first word in sorted order that matches it, else
    ``unresolved`` (ALL_CAPS once each ``*`` is ``A``) or ``fail``. A lone trailing ``*`` after a letter or digit
    (``my_struct_t*``) is also read as a C pointer: ``ok`` when the name without it is a word."""
    every = scan.corpus().every
    found = first_wildcard_match(pattern, every)
    if found is None and pattern.count("*") == 1 and pattern.endswith("*") and pattern[-2:-1].isalnum() \
            and pattern[:-1].split("::")[-1] in every:
        return "ok", f"`{pattern}` reads as a pointer to `{pattern[:-1].split('::')[-1]}`, found in tracked non-doc files"
    if found is not None:
        return "ok", f"`{pattern}` matches `{found}` in tracked non-doc files"
    if _ALLCAPS.match(pattern.replace("*", "A")):
        return "unresolved", f"`{pattern}` matches no word of the tracked non-doc files; it may be read outside this tree"
    return "fail", f"`{pattern}` not found in tracked non-doc files (no word matches it)"


def check_suffix_pair(scan: Scan, is_dir: Callable[[str], bool], bases: list[str], file: str, line: int, span: str,
                      ctx: str) -> bool:
    """Read ``NPY_INT32/64`` as the two names ``NPY_INT32`` and ``NPY_INT64``, each judged alone, unless ``NPY_INT32``
    is a directory at one of ``bases`` (``lib32/64``): then it is a path and nothing is claimed here."""
    names = braces.suffix_pair(span)
    if names is None or any(is_dir(posixpath.join(b, names[0])) for b in bases):
        return False
    for name in names:
        check_identifier(scan, file, line, name, ctx)
    declined.suffix_pair(scan, file, line, span, ctx, bases)
    return True
