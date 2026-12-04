# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shape of a path claim and its brace alternatives: ``src/a.{h,cpp}`` names ``src/a.h`` and ``src/a.cpp``, each judged on its own."""

from __future__ import annotations

import ast
import itertools
import re
from collections.abc import Iterator, Sequence
from typing import Callable

_EXT = (r"h|hh|hpp|hxx|c|cc|cpp|cxx|cu|i|py|pyx|pxd|pyi|bzl|bazel|md|rst|txt|yml|yaml|json|toml|cfg|ini|"
        r"mk|cmake|in|sh|bat|ps1|ver|js|ts|go|rs|java")
# A comma is a path character only inside a closed brace (`gone.{h,cpp}`; `a,b/c` is prose); the atomic group
# stops a `{` that opens no brace from also reading as a plain character, which keeps a match linear.
_FLAT = re.compile(
    rf"^(?:\.{{0,2}}/)?(?:[\w.@\-*<>}}]|(?>\{{(?:[\w.@\-*,]*+\}})?))+(?:/[\w.@\-*<>{{}},]*)+$"
    rf"|^(?:[\w\-*.]|\{{[\w\-*.]*,[\w\-*.,]*\}})+\.(?:(?:{_EXT})|\{{(?:{_EXT})(?:,(?:{_EXT}))*\}})$"
    rf"|^\{{[\w\-*.]+\.(?:{_EXT})(?:,[\w\-*.]+\.(?:{_EXT}))+\}}$")  # a brace of complete filenames: `{{a.h,b.h}}`
MAX_ALTERNATIVES = 16  # in total; a span with more is judged with each brace read as ``*``
_MAX_DEPTH = 32  # braces inside braces; a span nested deeper is no brace expansion


class _TooMany(Exception):
    """More alternatives, or a deeper nesting, than a path claim is read with."""


def _pairs(text: str) -> dict[int, int]:
    """The index of each ``{`` that a ``}`` closes, to that ``}``; a brace with no partner is a plain character."""
    open_at: list[int] = []
    pairs: dict[int, int] = {}
    for i, c in enumerate(text):
        if c == "{":
            open_at.append(i)
        elif c == "}" and open_at:
            pairs[open_at.pop()] = i
    return pairs


def pathlike(span: str) -> bool:
    """Whether ``span`` has the shape of a path claim, the braces inside a brace (``{src,{lib,include}}/a.h``) read as one level."""
    return _pathlike(span, 0)


def _filenames(span: str, pairs: dict[int, int], level: int) -> bool:
    """A span that is one brace of two or more options, each a filename by itself (``{a.{h,c},b.{h,c}}``), however many alternatives it spells."""
    cuts, i = [0], 1
    while i < len(span) - 1:
        if span[i] == ",":
            cuts.append(i)
        i = pairs[i] + 1 if i in pairs else i + 1
    cuts.append(len(span) - 1)
    options = [span[a + 1:b] for a, b in zip(cuts, cuts[1:], strict=False)]
    return len(options) > 1 and all("/" not in o and _pathlike(o, level + 1) for o in options)


def _pathlike(span: str, level: int) -> bool:
    if level > _MAX_DEPTH:
        return False
    pairs = _pairs(span)
    closes = set(pairs.values())
    out, depth, nested = [], 0, False
    for i, c in enumerate(span):
        if i in closes:
            depth -= 1
        if depth == 0 or (i not in pairs and i not in closes):  # a brace inside a closed brace is dropped
            out.append(c)
        if i in pairs:
            nested = nested or depth > 0
            depth += 1
    if _FLAT.match("".join(out)):
        return True
    alts = expand(span) if nested else None  # `{a.{h,c},b.h}`: dropping the inner braces loses the filenames, so each alternative is read
    if alts is None:  # past the cap the alternatives are not built: each option of a brace that is the whole span is read by itself
        return nested and pairs.get(0) == len(span) - 1 and _filenames(span, pairs, level)
    return all(_FLAT.match(a) is not None for a in alts)


def starred(path: str) -> str:
    """``path`` with each outermost closed brace, the braces inside it too, read as ``*``."""
    pairs = _pairs(path)
    out, i = [], 0
    while i < len(path):
        if i in pairs:
            out.append("*")
            i = pairs[i] + 1
        else:
            out.append(path[i])
            i += 1
    return "".join(out)


def expand(path: str) -> list[str] | None:
    """The alternatives ``path`` spells with its comma braces (left to right, nested ones in place), or ``None``.

    ``None`` when ``path`` has no comma brace, or would have more than :data:`MAX_ALTERNATIVES` alternatives.
    """
    pairs = _pairs(path)
    try:
        alts, has_comma = _sequence(path, pairs, 0, len(path), 0)
    except _TooMany:
        return None
    return list(dict.fromkeys(alts)) if has_comma else None


def over_cap(path: str) -> bool:
    """Whether ``path`` has a comma brace that would spell more than :data:`MAX_ALTERNATIVES` alternatives."""
    try:
        _sequence(path, _pairs(path), 0, len(path), 0)
    except _TooMany:
        return True
    return False


def _sequence(text: str, pairs: dict[int, int], lo: int, hi: int, depth: int) -> tuple[list[str], bool]:
    """The alternatives of ``text[lo:hi]``, and whether a brace in it has a comma; the count is checked before a string is built."""
    if depth > _MAX_DEPTH:
        raise _TooMany
    parts: list[list[str]] = []  # a literal run, or the options of a brace, in order; joined once at the end
    count, has_comma, i, run = 1, False, lo, lo
    while i < hi:
        if i not in pairs:
            i += 1
            continue
        end = pairs[i]
        options, comma = _group(text, pairs, i + 1, end, depth)
        count *= len(options)
        if count > MAX_ALTERNATIVES:
            raise _TooMany
        parts += [[text[run:i]], options]
        has_comma, i = has_comma or comma, end + 1
        run = i
    parts.append([text[run:hi]])
    return ["".join(p) for p in itertools.product(*parts)], has_comma


def _group(text: str, pairs: dict[int, int], lo: int, hi: int, depth: int) -> tuple[list[str], bool]:
    """The options of the brace around ``text[lo:hi]``: one per top-level comma, or the braced text as it is with none."""
    cuts, i = [lo - 1], lo
    while i < hi:
        if text[i] == ",":
            cuts.append(i)
            if len(cuts) > MAX_ALTERNATIVES:
                raise _TooMany
        i = pairs[i] + 1 if i in pairs else i + 1
    if len(cuts) == 1:
        inner, comma = _sequence(text, pairs, lo, hi, depth + 1)
        return [f"{{{x}}}" for x in inner], comma
    cuts.append(hi)
    options: list[str] = []
    for a, b in zip(cuts, cuts[1:], strict=False):
        options += _sequence(text, pairs, a + 1, b, depth + 1)[0]
        if len(options) > MAX_ALTERNATIVES:
            raise _TooMany
    return options, True


def judge(alts: list[str], resolve: Callable[[str], tuple[str, str] | None]) -> tuple[str, str] | None:
    """:func:`combine` of ``resolve`` on each alternative, or ``None`` when one is no path claim (then none is claimed ``ok``)."""
    got = [(a, resolve(a)) for a in alts]
    return None if any(r is None for _, r in got) else combine([(a, *r) for a, r in got if r])


def _definitions(body: Sequence[ast.AST]) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    """The functions and classes a scope defines: its own statements and those of its ``if``, ``try``, ``with`` and loops, not the ones inside a function."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield stmt
        else:
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
                    yield from _definitions([child])


def _defines(body: list[ast.stmt], chain: list[str]) -> str:
    """``ok``, ``fail`` or ``unresolved`` for ``chain`` (``Class::Inner::name``) defined in the scope ``body``.

    A class that has base classes may inherit the name it lacks, so a name missing from its body is ``unresolved``.
    """
    best = "fail"
    for node in _definitions(body):
        if node.name != chain[0]:
            continue
        if len(chain) == 1:
            return "ok"
        if not isinstance(node, ast.ClassDef):
            continue
        got = _defines(node.body, chain[1:])
        if got == "ok":
            return got
        if got == "unresolved" or node.bases or node.keywords:
            best = "unresolved"
    return best


def _module_defines(source: str, chain: list[str]) -> str:
    """:func:`_defines` for a module's source; ``unresolved`` when it does not parse."""
    try:
        return _defines(ast.parse(source.removeprefix("\ufeff")).body, chain)  # `ast.parse` rejects the byte order mark an editor writes
    except (SyntaxError, ValueError, RecursionError):
        return "unresolved"


def defined_in(files: list[str], read: Callable[[str], str], node: str) -> tuple[str, str]:
    """``(status, why)`` for a pytest ``node`` that every one of ``files`` must define (``tests/{a,b}.py::test_x``).

    ``TestApi::test_x`` is the ``test_x`` in the body of ``TestApi``, not one of another class or of a function.
    """
    chain = node.split("[")[0].split("::")  # a parameter id may hold `::`
    got = {f: _module_defines(read(f), chain) for f in files}
    missing = [f for f, s in got.items() if s == "fail"]
    open_ = [f for f, s in got.items() if s == "unresolved"]
    if missing:
        return "fail", f"not defined in {', '.join(missing)}"
    if open_:
        return "unresolved", f"{'::'.join(chain)} may be inherited from a base class, or the file does not parse, in {', '.join(open_)}"
    return "ok", f"defined in {', '.join(files)}"


def combine(verdicts: list[tuple[str, str, str]]) -> tuple[str, str]:
    """One verdict for alternatives' ``(alternative, status, why)``.

    Every ``ok*`` gives the first one's status and reason. Otherwise the worst: the first ``fail``, else the first
    that is not ``ok*``, with the alternative that failed named in the reason.
    """
    bad = [v for v in verdicts if not v[1].startswith("ok")]
    if not bad:
        return verdicts[0][1], verdicts[0][2]
    alt, status, why = next((v for v in bad if v[1] == "fail"), bad[0])
    return status, f"{alt}: {why}"
