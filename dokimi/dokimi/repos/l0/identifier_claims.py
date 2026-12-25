# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The identifier claim of a code span, and the two names a ``NPY_INT32/64`` span stands for (contract §8)."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Container
from typing import TYPE_CHECKING

from . import braces, cxx_members
from .identifiers import is_identifier
from .own_files import CorpusWords

if TYPE_CHECKING:
    from .core import Scan

# Names of naming conventions: guidance mentions them, code never needs to.
CONVENTION_WORDS = frozenset({"CamelCase", "camelCase", "PascalCase", "snake_case", "kebab_case",
                              "SCREAMING_SNAKE_CASE", "UPPER_CASE", "UPPER_SNAKE_CASE", "lower_case"})
_ALLCAPS = re.compile(r"^_*[A-Z][A-Z0-9_]{3,}$")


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
    segment no tracked C or C++ file declares a namespace or type is ``unresolved``: likely a name of another library (#2106).
    A word of the code is looked up in the type its ``a::b`` name gives, when the tree declares one (:mod:`.cxx_members`)."""
    if tok in scan.corpus().every:
        if member := cxx_members.verdict(scan, name, lambda words: tok if tok in words else None):
            return member
        if place := scan.corpus().in_comment.get(tok):
            return "ok_comment", f"`{tok}` found only in a comment, {place[0]}:{place[1]}"
        return "ok", f"`{tok}` found in tracked non-doc files"
    if _ALLCAPS.match(name):  # often an environment variable read by a tool, not by this code
        return "unresolved", f"`{tok}` not in tracked non-doc files; it may be read outside this tree"
    why = f"`{tok}` not found in tracked non-doc files"
    head = name.split("::")[0]
    if "::" in name and head not in scan.corpus().namespaces:
        return "unresolved", f"{why}; `{head}` is no namespace or type the tracked C/C++ files declare, so it is likely a name of another library"
    return "fail", why


def check_identifier(scan: Scan, file: str, line: int, span: str, ctx: str) -> None:
    """The claim of ``span`` if it is an identifier: ``ok`` when a tracked non-doc file has it, else ``unresolved`` (ALL_CAPS) or ``fail``.

    A call ``name(...)`` is the claim of ``name`` (``call_head``). A name with ``*`` wildcards (``time_*``) is a claim on the
    pattern, ``ok`` when a word of those files matches it."""
    span = call_head(span)
    if is_identifier(span) and span not in CONVENTION_WORDS:
        scan.add(file, line, "identifier", span, *identifier_verdict(scan, span, span.split("::")[-1]), ctx)
    elif _is_wildcard_name(span):
        scan.add(file, line, "identifier", span, *wildcard_verdict(scan, span), ctx)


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


def wildcard_matches(pattern: str, words: Collection[str]) -> list[str]:
    """The words of ``words`` that the last ``::`` segment of ``pattern`` matches (corpus words
    split at ``::``, so a qualified pattern is judged by its last segment); a segment with no ``*`` is looked up whole."""
    last = pattern.split("::")[-1]
    pieces = last.split("*")
    if len(pieces) == 1:
        return [last] if last in words else []
    return [w for w in words if _wildcard_match(pieces, w)]


def first_wildcard_match(pattern: str, words: Collection[str]) -> str | None:
    """The first of :func:`wildcard_matches` in sorted order."""
    return min(wildcard_matches(pattern, words), default=None)


def word_place(words: CorpusWords, word: str, files: Container[str] | None = None) -> str:
    """The first file whose code holds ``word``, else the first comment that does (``a comment, a.py:3``); only one of ``files`` when given, and empty when none is."""
    if held := words.holders.get(word):
        return next((f for f in held if files is None or f in files), "")
    path, line = words.in_comment[word]
    return f"a comment, {path}:{line}" if files is None or path in files else ""


def _pointee(pattern: str, words: Collection[str]) -> str | None:
    """The word of ``words`` that ``pattern``, read as a C pointer (a lone trailing ``*`` after a letter or digit), points to."""
    name = pattern[:-1].split("::")[-1]
    return name if pattern.count("*") == 1 and pattern.endswith("*") and name[-1:].isalnum() and name in words else None


def wildcard_verdict(scan: Scan, pattern: str) -> tuple[str, str]:
    """(status, why) of a wildcard name: ``ok`` naming the first word in sorted order that matches it and its file, else
    ``unresolved`` (ALL_CAPS once each ``*`` is ``A``) or ``fail``. A lone trailing ``*`` after a letter or digit
    (``my_struct_t*``) is also read as a C pointer: ``ok`` when the name without it is a word."""
    if member := cxx_members.verdict(scan, pattern, lambda words: first_wildcard_match(pattern, words) or _pointee(pattern, words)):
        return member
    every = scan.corpus().every
    found = first_wildcard_match(pattern, every)
    if found is None and (pointee := _pointee(pattern, every)):
        return "ok", f"`{pattern}` reads as a pointer to `{pointee}`, found in tracked non-doc files"
    if found is not None:
        return "ok", f"`{pattern}` matches `{found}` in {word_place(scan.corpus(), found)}"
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
    return True
