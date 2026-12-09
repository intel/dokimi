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


# Where a type goes on past a line break: after one of these, or before one (``A |\n B``, ``Map<\n K, V>``).
_TYPE_JOINS = frozenset({"|", "&", ":", "=>", ",", "<", ".", "=", "[", ";", "?", "extends", "keyof", "typeof"})


def _skip_annotation(sig: list, j: int, text: str) -> int:
    """From the ``:`` of a TypeScript annotation at ``sig[j]`` (``o1: Pair<string, number>``), the index of the ``=``,
    ``,`` or ``;`` that ends it, of a closer it is inside, or of the token after a line break that starts a new
    statement (``let selected: number\nconsume(o1)``). Brackets and angle brackets nest."""
    angle = depth = 0
    j += 1
    while j < len(sig):
        start, _, value = sig[j]
        before = sig[j - 1]
        if depth == angle == 0 and "\n" in text[before[0] + len(before[2]) : start] \
                and before[2] not in _TYPE_JOINS and value not in _TYPE_JOINS:
            return j  # automatic semicolon insertion ends the declaration here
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


def _declarators(sig: list, k: int, text: str) -> tuple[list[int], int, set[int]]:
    """The indexes of the names bound by the declaration whose keyword is before ``sig[k]``, the index where it
    ends, and the indexes inside its type annotations: a type annotation after a name or pattern binds nothing."""
    from pygments.token import Name

    head = [v for _, _, v in sig[max(0, k - 4) : k - 1]]
    in_loop = head[-2:] == ["for", "("] or head[-3:] == ["for", "await", "("]
    names: list[int] = []
    types: set[int] = set()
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
                    colon, j = j, _skip_annotation(sig, j, text)
                    types.update(range(colon + 1, j))
                continue
        if value in _OPEN:
            depth += 1
        elif value in _CLOSE:
            depth -= 1
        j += 1
    return names, j, types


def _loop_scope(sig: list, k: int, ends: dict[int, int], text: str) -> tuple[int, int] | None:
    """For a ``let`` or ``const`` at ``sig[k]`` in a ``for`` head, the text range of the loop: its head and its body
    (a ``{ }`` block, or the statement up to its ``;`` or the ``}`` that closes a block it holds). None for any other
    declaration."""
    from pygments.token import Punctuation

    head = [v for _, _, v in sig[max(0, k - 3) : k]]
    if sig[k][2] == "var" or not (head[-2:] == ["for", "("] or head == ["for", "await", "("]):
        return None
    body = _skip_group(sig, k - 1)  # after the head's ``)``
    if body < len(sig) and sig[body][1] in Punctuation and sig[body][2] == "{":
        return sig[k - 1][0], ends.get(body, len(text))
    depth = 0
    for i, _, value in sig[body:]:
        depth += (value in _OPEN) - (value in _CLOSE)
        if (depth <= 0 and value in (";", "}")) or depth < 0:
            return sig[k - 1][0], i + (value == "}" and depth == 0)
    return sig[k - 1][0], len(text)


_CONTROL = frozenset({"if", "for", "while", "switch", "catch", "with"})


def _function_body(sig: list, opener: int) -> bool:
    """Whether the ``{`` at ``sig[opener]`` opens a function body: after ``=>``, or after the ``)`` of a parameter
    list (not of an ``if``, ``for``, ``while``, ``switch``, ``catch`` or ``with``)."""
    before = sig[opener - 1][2] if opener else ""
    if before != ")":
        return before == "=>"
    depth = 0
    for n in range(opener - 1, -1, -1):
        value = sig[n][2]
        depth += (value == ")") - (value == "(")
        if depth == 0:
            return n == 0 or sig[n - 1][2] not in _CONTROL
    return False


def _declared(sig: list, text: str) -> tuple[dict[str, list[tuple[int, int]]], set[int], set[int]]:
    """For each name a ``var``, ``const`` or ``let`` statement binds, the text ranges it is visible in (the innermost
    ``{ }`` around the keyword, the loop for one in a ``for`` head, the function or the file for a ``var``); the offsets of
    the bound names
    themselves; and the indexes of the tokens in their type annotations."""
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
    types: set[int] = set()
    stack = []
    for k, (_, token, value) in enumerate(sig):
        if token in Punctuation and value == "{":
            stack.append(k)
        elif token in Punctuation and value == "}" and stack:
            stack.pop()
        elif value in _DECLARATIONS and token in Keyword and not (k and sig[k - 1][2] == "."):
            blocks = [b for b in stack if _function_body(sig, b)] if value == "var" else stack
            block = (sig[blocks[-1]][0], ends.get(blocks[-1], len(text))) if blocks else (0, len(text))
            scope = _loop_scope(sig, k, ends, text) or block
            names, _, annotated = _declarators(sig, k + 1, text)  # one inside its initializer is found as k goes on
            types |= annotated
            for n in names:
                scopes.setdefault(sig[n][2], []).append(scope)
                at.add(sig[n][0])
    return scopes, at, types


def _type_arguments(sig: list, n: int, depth: int) -> bool:
    """Whether the ``<`` at ``sig[n]``, outside any element, follows a name, ``)`` or ``]``: the type arguments of a
    generic call or type (``useState<string>(o1)``), not a tag."""
    from pygments.token import Name

    return depth == 0 and n > 0 and sig[n][2] == "<" and (sig[n - 1][1] in Name or sig[n - 1][2] in (")", "]"))


def _jsx_text(sig: list) -> set[int]:
    """The indexes of the words of JSX element text (``<option>o1</option>``): text, not a variable."""
    from pygments.token import Name, Punctuation

    found: set[int] = set()
    depth, in_tag, closing, self_closing = 0, False, False, False
    saved: list[tuple[int, bool]] = []  # the element depth and tag state outside each ``{ }``
    for n, (_, token, value) in enumerate(sig):
        if token in Punctuation:
            if value in ("<", "</") and not _type_arguments(sig, n, depth):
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
    scopes, declared_at, types = _declared(sig, text)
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
        if n in text_words or n in types or before in (".", "?.", "type", "interface") \
                or (after == ":" and before in ("{", ",")):
            continue
        if any(a <= i < b for a, b in scopes[value]):
            found.add(i)
    return found
