# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The offsets of a JavaScript or TypeScript variable that a model-like word names (``const o1 = first.opacity``)."""

from __future__ import annotations

import re

_JS_FILES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
_JSX_FILES = (".jsx", ".tsx")
_DECLARATIONS = frozenset({"var", "const", "let"})
_OPEN, _CLOSE = "{[(", "}])"


def _skip_group(sig: list, j: int) -> int:
    """The index after the closer that matches the opener at ``sig[j]``."""
    depth = 0
    while j < len(sig):
        value = sig[j][2]
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return j


def _pattern_names(sig: list, j: int) -> tuple[list[int], int]:
    """The indexes of the names a destructuring pattern binds, from its opener at ``sig[j]``, and the index after its
    closer. A key before ``:`` binds nothing, nor does a computed key (``{[o1]: value}``); a default value after ``=``
    is an expression."""
    from pygments.token import Name, Operator

    names: list[int] = []
    openers: list[str] = []
    default_at: int | None = None
    while j < len(sig):
        _, token, value = sig[j]
        if value == "[" and openers and openers[-1] == "{" and default_at is None and sig[j - 1][2] in ("{", ","):
            j = _skip_group(sig, j)  # a computed key: an expression, whose target comes after the ``:``
            continue
        if value in _OPEN:
            openers.append(value)
        elif value in _CLOSE:
            openers.pop()
            if not openers:
                return names, j + 1
            if default_at is not None and len(openers) < default_at:
                default_at = None
        elif value == "=" and token in Operator and default_at is None:
            default_at = len(openers)
        elif value == "," and default_at == len(openers):
            default_at = None
        elif token in Name and default_at is None and (j + 1 >= len(sig) or sig[j + 1][2] != ":"):
            names.append(j)
        j += 1
    return names, j


def _skip_annotation(sig: list, j: int) -> int:
    """From the ``:`` of a TypeScript annotation at ``sig[j]`` (``o1: Pair<string, number>``), the index of the ``=``,
    ``,`` or ``;`` that ends it, or of a closer it is inside. Brackets and angle brackets nest."""
    angle = depth = 0
    j += 1
    while j < len(sig):
        value = sig[j][2]
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            if depth == 0:
                return j
            depth -= 1
        elif depth == 0 and value == "<":
            angle += 1
        elif depth == 0 and value in (">", ">>", ">>>"):
            angle = max(0, angle - len(value))
        elif depth == 0 and angle == 0 and value in ("=", ",", ";"):
            return j
        j += 1
    return j


# An operator that cannot start a statement, so a line that begins with it goes on with the line before
# (``1\n + 2``). ``++``, ``--``, ``!``, ``~`` and a word such as ``typeof`` can, so a new line before one ends it.
_CONTINUING_WORDS = frozenset({"in", "instanceof"})
_STARTING_OPERATORS = frozenset({"++", "--", "!", "~"})


def _statement_ends(sig: list, j: int, text: str, want_target: bool, in_loop: bool) -> bool:
    """Whether the token at ``sig[j]``, at the top level of a declaration, ends it: a ``;``, the ``of`` or ``in`` of a
    ``for`` loop's head, or a new line that goes on with a statement of its own. In any other declaration ``in`` is an
    operator of an initializer (``const first = "x" in settings, o1 = first``), and a property (``options.of``) is
    never a separator."""
    from pygments.token import Operator

    start, token, value = sig[j]
    if want_target:
        return False
    previous = sig[j - 1]
    if value == ";" or (in_loop and value in ("of", "in") and previous[2] != "."):
        return True
    if "\n" not in text[previous[0] : start] or previous[2] in (",", "=") or previous[1] in Operator \
            or value in _OPEN + ".,":
        return False
    if token in Operator.Word:
        return value not in _CONTINUING_WORDS
    return token not in Operator or value in _STARTING_OPERATORS


def _declarators(sig: list, k: int, text: str) -> tuple[list[int], int]:
    """The indexes of the names bound by the declaration whose keyword is before ``sig[k]``, and the index where it
    ends. A type annotation after a name or pattern binds nothing."""
    from pygments.token import Name

    head = [v for _, _, v in sig[max(0, k - 4) : k - 1]]
    in_loop = head[-2:] == ["for", "("] or head[-3:] == ["for", "await", "("]
    names: list[int] = []
    want_target, depth, j = True, 0, k
    while j < len(sig):
        _, token, value = sig[j]
        if depth == 0:
            if _statement_ends(sig, j, text, want_target, in_loop):
                break
            if value == "," and not want_target:
                want_target = True
                j += 1
                continue
            if want_target and (value in ("{", "[") or token in Name):
                if value in ("{", "["):
                    bound, j = _pattern_names(sig, j)
                    names += bound
                else:
                    names.append(j)
                    j += 1
                want_target = False
                if j < len(sig) and sig[j][2] == ":":
                    j = _skip_annotation(sig, j)
                continue
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            depth -= 1
        j += 1
    return names, j


def _declared(sig: list, text: str) -> tuple[dict[str, list[tuple[int, int]]], set[int]]:
    """For each name a ``var``, ``const`` or ``let`` statement binds, the text ranges of the blocks it is declared in
    (the innermost ``{ }`` around the keyword, or the whole file); and the offsets of the bound names themselves."""
    from pygments.token import Keyword, Punctuation

    ends: dict[int, int] = {}  # each block opener's index: the offset of its closer
    stack: list[int] = []
    for n, (i, token, value) in enumerate(sig):
        if token in Punctuation and value == "{":
            stack.append(n)
        elif token in Punctuation and value == "}" and stack:
            ends[stack.pop()] = i
    scopes: dict[str, list[tuple[int, int]]] = {}
    at: set[int] = set()
    stack = []
    for k, (_, token, value) in enumerate(sig):
        if token in Punctuation and value == "{":
            stack.append(k)
        elif token in Punctuation and value == "}" and stack:
            stack.pop()
        elif value in _DECLARATIONS and token in Keyword and not (k and sig[k - 1][2] == "."):
            scope = (sig[stack[-1]][0], ends.get(stack[-1], len(text))) if stack else (0, len(text))
            for n in _declarators(sig, k + 1, text)[0]:  # a declaration inside its initializer is found as k goes on
                scopes.setdefault(sig[n][2], []).append(scope)
                at.add(sig[n][0])
    return scopes, at


def _jsx_text(sig: list) -> set[int]:
    """The indexes of the words of JSX element text (``<option>o1</option>``): text, not a variable."""
    from pygments.token import Name, Punctuation

    found: set[int] = set()
    depth, in_tag, closing, self_closing = 0, False, False, False
    saved: list[tuple[int, bool]] = []  # the element depth and tag state outside each ``{ }``
    for n, (_, token, value) in enumerate(sig):
        if token in Punctuation:
            if value in ("<", "</"):
                in_tag, closing, self_closing = True, value == "</", False
            elif value == "/" and in_tag:
                self_closing = True
            elif value == ">" and in_tag:
                in_tag = False
                depth += -1 if closing else 0 if self_closing else 1
            elif value in ("<>", "</>"):
                depth += 1 if value == "<>" else -1
            elif value == "{":
                saved.append((depth, in_tag))
                depth, in_tag = 0, False
            elif value == "}" and saved:
                depth, in_tag = saved.pop()
        elif token in Name and depth > 0 and not in_tag:
            found.add(n)
    return found


def js_bindings(where: str, text: str, matches: list[re.Match]) -> set[int]:
    """Offsets where a model-like word is a declared JS variable or a use of it inside the block that declares it. A
    property (``models.o1``, a key ``{o1: 1}``), JSX text, a string literal and a comment are not, so they stay
    mentions."""
    if not where.endswith(_JS_FILES):
        return set()
    # mutation-ok[drop-filter]: skips the lexer early; a declared name is an identifier, so the result is the same
    names = {m.group() for m in matches if m.group().isidentifier()}
    if not names:
        return set()

    from pygments.lexers.javascript import JavascriptLexer
    from pygments.lexers.jsx import JsxLexer
    from pygments.token import Comment, Name, Text

    lexer = JsxLexer() if where.endswith(_JSX_FILES) else JavascriptLexer()
    sig = [(i, t, v) for i, t, v in lexer.get_tokens_unprocessed(text) if t not in Comment and t not in Text]
    scopes, declared_at = _declared(sig, text)
    if not names & scopes.keys():
        return set()
    text_words = _jsx_text(sig) if where.endswith(_JSX_FILES) else set()
    found: set[int] = set()
    for n, (i, token, value) in enumerate(sig):
        if value not in names or value not in scopes or token not in Name or token in Name.Tag or token in Name.Attribute:
            continue
        if i in declared_at:
            found.add(i)
            continue
        before = sig[n - 1][2] if n else ""
        after = sig[n + 1][2] if n + 1 < len(sig) else ""
        if n in text_words or before in (".", "?.") or (after == ":" and before in ("{", ",")):
            continue
        if any(a <= i < b for a, b in scopes[value]):
            found.add(i)
    return found
