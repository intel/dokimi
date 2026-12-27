# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shape of a path claim and its brace alternatives: ``src/a.{h,cpp}`` names ``src/a.h`` and ``src/a.cpp``, each judged on its own."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence
from typing import Callable

from dokimi.brace_alternatives import MAX_DEPTH, expand as expand, over_cap as over_cap, pairs as _pairs

from .generated import GENERATES_IT

_EXT = (r"h|hh|hpp|hxx|c|cc|cpp|cxx|cu|i|py|pyx|pxd|pyi|bzl|bazel|md|rst|txt|yml|yaml|json|toml|cfg|ini|"
        r"mk|cmake|in|sh|bat|ps1|ver|js|ts|go|rs|java")
# A comma is a path character only inside a closed brace (`gone.{h,cpp}`; `a,b/c` is prose); the atomic group
# stops a `{` that opens no brace from also reading as a plain character, which keeps a match linear.
_FLAT = re.compile(
    rf"^(?:\.{{0,2}}/)?(?:[\w.@\-*?<>}}]|(?>\{{(?:[\w.@\-*?,]*+\}})?))+(?:/[\w.@\-*?<>{{}},]*)+$"
    rf"|^(?:[\w\-*?.]|\{{[\w\-*?.]*,[\w\-*?.,]*\}})+\.(?:(?:{_EXT})|\{{(?:{_EXT})(?:,(?:{_EXT}))*\}})(?:\.src)?$"  # `.src`: a NumPy template (`loops.c.src`), only after an _EXT extension
    rf"|^\{{[\w\-*?.]+\.(?:{_EXT})(?:\.src)?(?:,[\w\-*?.]+\.(?:{_EXT})(?:\.src)?)+\}}$")  # a brace of complete filenames: `{{a.h,b.h}}`, a template included
_MAX_DEPTH = MAX_DEPTH  # a span nested deeper is no brace expansion; a span with more than MAX_ALTERNATIVES is judged with each brace read as ``*``
MIXED = "its alternatives are explained by different rules, so no one policy settles it"
_BLANKS = re.compile(r"(?<=[{,])[ \t]+|(?<![ \t])[ \t]+(?=[,}])")  # a run is matched from its start only, which keeps a long one linear


def without_blanks(span: str) -> str:
    """``span`` without the blanks after a ``{`` or ``,`` and before a ``,`` or ``}`` of a closed brace that holds a comma (``src/{a, b}.h``, ``{ a ,b }``).

    A blank before or after a brace, also a nested one (``src {a, b}.h``, ``{a,{b,c} d}``), inside a name (``{a b}``) or in an unclosed brace stays.
    """
    pairs = _pairs(span)
    out, i = [], 0
    while i < len(span):
        end = pairs.get(i, i) + 1
        part = span[i:end]
        out.append(_BLANKS.sub("", part) if "," in part[1:] else part)
        i = end
    return "".join(out)


def pathlike(span: str) -> bool:
    """Whether ``span`` has the shape of a path claim, the braces inside a brace (``{src,{lib,include}}/a.h``) read as one level and the blanks in a brace dropped (:func:`without_blanks`).

    A ``?`` is a wildcard as ``*`` is; ``.*?`` is a regular expression's lazy quantifier, so a span with one is no path."""
    return ".*?" not in span and _pathlike(without_blanks(span), 0)


_PAIR = re.compile(r"^([A-Za-z_]\w*?)(?<!\d)(\d+)/(\d+)$")  # the stem ends in a non-digit, so a digit run is not retried at each of its digits


def suffix_pair(span: str) -> tuple[str, str] | None:
    """The two names ``NPY_INT32/64`` stands for (``NPY_INT32``, ``NPY_INT64``), or ``None`` for a span of another shape."""
    m = _PAIR.match(span)
    return None if m is None else (m[1] + m[2], m[1] + m[3])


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


def judge(alts: list[str], resolve: Callable[[str], tuple[str, str] | None],
          explain: Callable[[str, str], frozenset[str]] = lambda _s, _w: frozenset()) -> tuple[str, str] | None:
    """:func:`combine` of ``resolve`` on each alternative, or ``None`` when one is no path claim (then none is claimed ``ok``).

    ``explain(status, why)`` names what explains a verdict (empty: nothing); a verdict may have several. An explained
    alternative comes after the others, the one with the fewest explanations first, so the combined verdict names an
    unexplained one, else one that holds only the explanations all of them share. When the explained alternatives share
    none, no one rule settles the claim: the combined reason ends with ``MIXED``, for this claim only.
    """
    got = [(a, resolve(a)) for a in alts]
    if any(r is None for _, r in got):
        return None
    why_of = {(a, r[0], r[1]): explain(r[0], r[1]) for a, r in got if r}  # mutation-ok[drop-filter]: no verdict is None here, `if r` only narrows the type
    verdicts = sorted(why_of, key=lambda v: (bool(why_of[v]), len(why_of[v])))
    status, why = combine(verdicts)
    explained = [k for k in why_of.values() if k]
    if explained and not frozenset.intersection(*explained):
        return status, f"{why}; {MIXED}"
    return status, why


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


def defined_in(files: list[str], read: Callable[[str], str], node: str, any_file: bool) -> tuple[str, str]:
    """``(status, why)`` for a pytest ``node`` that every one of ``files`` must define (``tests/{a,b}.py::test_x``).

    ``TestApi::test_x`` is the ``test_x`` in the body of ``TestApi``, not one of another class or of a function.
    ``any_file``: the files are the matches of one name (``test_a.py`` in two directories), which stands for one of them, so one that defines it is enough.
    """
    chain = node.split("[")[0].split("::")  # a parameter id may hold `::`
    got = {f: _module_defines(read(f), chain) for f in files}
    if any_file and (found := [f for f, s in got.items() if s == "ok"]):
        return "ok", f"defined in {', '.join(found)}"
    missing = [f for f, s in got.items() if s == "fail"]
    open_ = [f for f, s in got.items() if s == "unresolved"]
    if any_file and open_:
        missing = []  # one of the files may define it
    if missing:
        return "fail", f"not defined in {', '.join(missing)}"
    if open_:
        return "unresolved", f"{'::'.join(chain)} may be inherited from a base class, or the file does not parse, in {', '.join(open_)}"
    return "ok", f"defined in {', '.join(files)}"


def _empty_glob(verdict: tuple[str, str, str]) -> bool:
    """Whether the failed alternative holds a wildcard and failed because nothing in its existing directory matches it."""
    alt, _, why = verdict
    return any(c in alt for c in "*?[") and "/ exists but nothing in it matches " in why


def combine(verdicts: list[tuple[str, str, str]]) -> tuple[str, str]:
    """One verdict for alternatives' ``(alternative, status, why)``.

    Every ``ok*`` gives the first one's status and reason. Otherwise the worst: the first ``fail``, else the first
    that no build rule declares (a reason without ``GENERATES_IT``: the claim is settled only when every alternative
    is), else the first, with the alternative that failed named in the reason. Except that wildcard alternatives
    that match nothing in a directory that exists (``*.{yml,yaml}`` in a tree of ``.yml``) make ``unresolved``,
    not ``fail``, when no other alternative fails and another is ``ok*``: every alternative is then named.
    An ``unresolved`` alternative is no failure, so it does not stop that.
    """
    bad = [v for v in verdicts if not v[1].startswith("ok")]
    if not bad:
        return verdicts[0][1], verdicts[0][2]
    failed = [v for v in bad if v[1] == "fail"]
    if failed and len(bad) < len(verdicts) and all(_empty_glob(v) for v in failed):
        return "unresolved", "; ".join(f"{alt}: {why}" for alt, _, why in verdicts)
    alt, status, why = next(iter(failed), None) or next((v for v in bad if GENERATES_IT not in v[2]), bad[0])
    return status, f"{alt}: {why}"
