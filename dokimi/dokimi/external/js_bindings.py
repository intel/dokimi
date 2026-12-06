# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The offsets of a JavaScript or TypeScript variable that a model-like word names (``const o1 = first.opacity``)."""

from __future__ import annotations

import re

_JS_FILES = (".js", ".mjs", ".cjs", ".ts", ".tsx")
_DECLARATIONS = frozenset({"var", "const", "let"})
_OPEN, _CLOSE = "{[(", "}])"


def _pattern_names(sig: list, j: int) -> tuple[list[str], int]:
    """The names a destructuring pattern binds, from its opener at ``sig[j]``, and the index after its closer.
    A key before ``:`` binds nothing; a default value after ``=`` is an expression."""
    from pygments.token import Name, Operator

    names: list[str] = []
    depth = 0
    default_at: int | None = None
    while j < len(sig):
        _, token, value = sig[j]
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            depth -= 1
            if depth == 0:
                return names, j + 1
            if default_at is not None and depth < default_at:
                default_at = None
        elif value == "=" and token in Operator and default_at is None:
            default_at = depth
        elif value == "," and default_at == depth:
            default_at = None
        elif token in Name and default_at is None and (j + 1 >= len(sig) or sig[j + 1][2] != ":"):
            names.append(value)
        j += 1
    return names, j


def _statement_ends(sig: list, j: int, text: str, want_target: bool) -> bool:
    """Whether the token at ``sig[j]``, at the top level of a declaration, ends it: a ``;``, the ``of`` or ``in`` of a
    loop, or a new line that goes on with a statement of its own."""
    from pygments.token import Operator

    start, _, value = sig[j][0], sig[j][1], sig[j][2]
    if want_target:
        return False
    if value in (";", "of", "in"):
        return True
    previous = sig[j - 1]
    return "\n" in text[previous[0] : start] and previous[2] not in (",", "=") and previous[1] not in Operator \
        and value not in _OPEN + ".,"


def _declarators(sig: list, k: int, text: str) -> tuple[set[str], int]:
    """The names bound by the declaration whose keyword is before ``sig[k]``, and the index where it ends."""
    from pygments.token import Name

    names: set[str] = set()
    want_target, depth, j = True, 0, k
    while j < len(sig):
        _, token, value = sig[j]
        if depth == 0:
            if _statement_ends(sig, j, text, want_target):
                break
            if value == "," and not want_target:
                want_target = True
                j += 1
                continue
            if want_target and value in ("{", "["):
                bound, j = _pattern_names(sig, j)
                names.update(bound)
                want_target = False
                continue
            if want_target and token in Name:
                names.add(value)
                want_target = False
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            depth -= 1
        j += 1
    return names, j


def _declared(sig: list, text: str) -> set[str]:
    """Every name a ``var``, ``const`` or ``let`` statement binds: each declarator, and destructured names."""
    from pygments.token import Keyword

    declared: set[str] = set()
    k = 0
    while k < len(sig):
        _, token, value = sig[k]
        k += 1
        if value in _DECLARATIONS and token in Keyword and not (k > 1 and sig[k - 2][2] == "."):
            declared |= _declarators(sig, k, text)[0]  # a declaration inside its initializer is found as k goes on
    return declared


def js_bindings(where: str, text: str, matches: list[re.Match]) -> set[int]:
    """Offsets where a model-like word is a declared JS variable or a use of it. A property (``models.o1``, a key
    ``{o1: 1}``), a string literal and a comment are not, so they stay mentions."""
    if not where.endswith(_JS_FILES):
        return set()
    # mutation-ok[drop-filter]: skips the lexer early; a declared name is an identifier, so the result is the same
    names = {m.group() for m in matches if m.group().isidentifier()}
    if not names:
        return set()

    from pygments.lexers.javascript import JavascriptLexer
    from pygments.token import Comment, Name, Text

    sig = [(i, t, v) for i, t, v in JavascriptLexer().get_tokens_unprocessed(text) if t not in Comment and t not in Text]
    declared = _declared(sig, text) & names
    if not declared:
        return set()
    found: set[int] = set()
    for n, (i, token, value) in enumerate(sig):
        if token not in Name or value not in declared:
            continue
        before = sig[n - 1][2] if n else ""
        after = sig[n + 1][2] if n + 1 < len(sig) else ""
        if before in (".", "?.") or (after == ":" and before in ("{", ",")):
            continue
        found.add(i)
    return found
