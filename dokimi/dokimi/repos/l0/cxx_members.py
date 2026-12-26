# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The member of a C or C++ type an ``a::b`` name claims, looked up in the type's own body (contract §8, #2133).

A file is read in one pass over its tokens with a stack of open braces, once per scan and only when a claim names a scope it
holds."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import comments, namespaces
from .own_files import _word_pattern

if TYPE_CHECKING:
    from .core import Scan

_WORDS = r"\w+|::|->|[<>(){};:*]"  # the `*` of `S::*p` keeps `p` from being read as `S::p`
# A preprocessor directive with its `\` continuation lines is one token: what it holds ends no head and opens no body
_DIRECTIVE = (r"^[ \t]*#[ \t]*(?P<directive>(?:define|undef|if|ifdef|ifndef|elif|elifdef|elifndef|else|endif|include|include_next|"
              r"import|line|error|warning|pragma)\b[^\n\\]*(?:\\(?:\r?\n|.)?[^\n\\]*)*)")
_TOKEN = re.compile(rf"{_DIRECTIVE}|{_WORDS}", re.MULTILINE)
# The keyword of a declaration with what may stand before the name, as `namespaces._TYPE` reads it, up to the name
_HEAD = re.compile(
    rf"(?:class|struct|union|enum(?:\s+(?:class|struct))?)\s+(?:{namespaces._ATTRIBUTE}|alignas\s*{namespaces._ARGS}\s*)*"
    rf"(?:[A-Z][A-Z0-9_]*\s+)?(?!final\b)({namespaces._NAME})")
# `Tag{}`, `Tag{{1}}` or `decltype(f()){}` as a template argument: its braces open no body
_BRACES = r"\{(?:[^{};]|\{[^{};]*\})*\}(?=\s*[,>])"
_BRACED_ARGUMENT = re.compile(rf"[<,]\s*[\w:]+\s*(?:{namespaces._ARGS}\s*)?{_BRACES}")
_NO_BRACES = str.maketrans("{}", "  ")  # a space for each, so no offset moves
_KEYWORDS = frozenset({"class", "struct", "union", "enum"})
_INCLUDE_OR_CALL = r"^[ \t]*#[ \t]*(?:include|include_next|import)\b|\b(_*[A-Z][A-Z0-9_]+)\s*\("
_MAY_DECLARE = re.compile(rf"{_INCLUDE_OR_CALL}|^[ \t]*_*[A-Z][A-Z0-9_]+[ \t]*(?:;[ \t]*)?$", re.MULTILINE)
_ENUM_MAY_DECLARE = re.compile(_INCLUDE_OR_CALL, re.MULTILINE)  # a last enumerator alone on its line is no macro
_ENUM_WORD = re.compile(r"\benum\b")
OF_TYPE = "of the type `"  # in each reason but `ok` of a member judged in its type; `config._settle_name` reads it


@dataclass
class _Pending:
    """The head of a declaration read so far, from its name to the ``{`` or ``;`` that ends it."""

    name: str
    enum: bool
    after: int  # where the name ends: the tokens before it are the keyword's
    angles: int = 0  # the open `<` of a specialisation's arguments
    based: bool = False
    scoped: bool = False  # a `::` waits for the name after it
    parens: int = 0  # the open `(` of its arguments or base clause

    def parenthesized(self, tok: str) -> bool:
        """Whether ``tok`` is in a ``(...)`` there, where ``<``, ``>`` and braces are not the declaration's."""
        if not (self.parens or tok == "(" and (self.angles or self.based)):
            return False  # mutation-ok[return-none]: the one caller tests only the truth of the result
        self.parens += (tok == "(") - (tok == ")")
        return True


@dataclass
class _File:
    """What one file says of the scopes it names; ``bodies`` are ``(start, end, is an enum)`` in ``text``, none inside another of its name."""

    text: str
    bodies: dict[str, list[tuple[int, int, bool]]] = field(default_factory=dict)
    based: set[str] = field(default_factory=set)
    forward: set[str] = field(default_factory=set)
    namespaces: set[str] = field(default_factory=set)
    spelled: dict[str, set[str]] = field(default_factory=dict)  # `S` -> each `m` of an `S::m` or `S<...>::m`
    unbalanced: bool = False  # a `}` closes nothing: an `#else` branch may have closed a body early


class _Reader:
    """One pass over the tokens of a text whose literals are blanked, filling a :class:`_File`."""

    def __init__(self, text: str) -> None:
        self.file = _File(_BRACED_ARGUMENT.sub(lambda m: m[0].translate(_NO_BRACES), text))
        self._open: list[tuple[str, int, bool] | None] = []  # each open `{`: the type whose body it opens, if one
        self._names: dict[str, int] = {}  # how many bodies of a name are open
        self._pending: _Pending | None = None
        self._namespace = False  # between `namespace` and its `{`, `;` or `=`
        self._angles: list[str] = []  # each open `<` as the word before it, each open `(` as itself
        self._prev = self._scope = ""  # the token before; the scope before a `::`, waiting for its member

    def read(self) -> _File:
        for m in _TOKEN.finditer(self.file.text):
            tok = m.group()
            if directive := m["directive"]:
                self._spell(directive)
                continue
            self._qualify(tok)
            if self._pending is not None and m.start() >= self._pending.after:
                if self._pending.parenthesized(tok):
                    continue
                self._head(self._pending, tok)
            if tok in _KEYWORDS and self._pending is None:
                self._declare(m.start(), tok == "enum")
            elif tok in "{};":
                self._brace(tok, m.start())
            elif tok == "namespace" or self._namespace and tok.isidentifier():
                self._namespace = True
                self.file.namespaces.add(tok)
        while self._open:  # a body that never closes runs to the end of the file
            self._close(len(self.file.text))
        return self.file

    def _spell(self, directive: str) -> None:
        """Record what a directive spells (``#define DRAW(w) w.Widget::draw()``), apart from the state of the file's own tokens."""
        reader = _Reader("")
        reader.file = self.file
        for tok in re.findall(_WORDS, directive):
            reader._qualify(tok)

    def _qualify(self, tok: str) -> None:
        """Record ``m`` of ``S::m``, with template arguments between them too: the word before a ``<`` comes back at its ``>``."""
        if self._scope and tok == "template":  # `S::template m<int>`
            return
        if self._scope and tok.isidentifier():
            self.file.spelled.setdefault(self._scope, set()).add(tok)
        self._scope = self._prev if tok == "::" else ""
        if tok in ("<", "("):
            self._angles.append(self._prev if tok == "<" else tok)
        elif tok in "{};":
            self._angles.clear()
        elif tok == ")":
            while self._angles and self._angles.pop() != "(":
                pass
        elif tok == ">" and self._angles and self._angles[-1] != "(":
            tok = self._angles.pop()
        self._prev = tok if tok.isidentifier() else ""

    def _declare(self, at: int, enum: bool) -> None:
        head = _HEAD.match(self.file.text, at)
        self._pending = _Pending(head[1], enum, head.end()) if head else None

    def _head(self, head: _Pending, tok: str) -> None:
        """Read ``tok`` after the name of ``head``: a base clause, a specialisation's arguments, ``final`` and an outer type before
        a ``::`` keep it a declaration; any other token (``struct A *f()``, ``template <class A>``) makes it none."""
        if head.based or tok in "{;":
            return
        if tok in "<>":
            head.angles += 1 if tok == "<" else -1
            if head.angles < 0:
                self._pending = None
        elif head.angles or tok == "final":
            return
        elif tok == ":":
            head.based = True
        elif tok == "::":
            head.scoped = True
        # mutation-ok[drop-clause]: a claim looks up identifiers only, so a name such as `(` is never read
        elif head.scoped and tok.isidentifier():
            head.name, head.scoped = tok, False
        else:
            self._pending = None

    def _brace(self, tok: str, at: int) -> None:
        head, self._pending, self._namespace = self._pending, None, False
        if tok == "{":
            self._open.append((head.name, at + 1, head.enum) if head else None)
            if head:
                self._names[head.name] = self._names.get(head.name, 0) + 1
                self.file.bodies.setdefault(head.name, [])
                if head.based and not head.enum:
                    self.file.based.add(head.name)
        elif tok == ";" and head:
            self.file.forward.add(head.name)
        elif tok == "}":
            self._close(at)

    def _close(self, at: int) -> None:
        if not self._open:
            self.file.unbalanced = True
            return
        body = self._open.pop()
        if body:
            name, start, enum = body
            self._names[name] -= 1
            if not self._names[name]:  # a body inside another of its name is part of that one: no text is read twice
                self.file.bodies[name].append((start, at, enum))


def _read(scan: Scan, path: str) -> _File:
    """The :class:`_File` of ``path``, read once per scan; one that is no C or C++ file has only what it spells, and a Rust file its scopes."""
    cache: dict[str, _File] = scan.cached("cxx_files", dict)
    if path not in cache:
        code = comments.split(path, scan.text(path))[0]
        if path.lower().endswith(namespaces.CXX_SUFFIXES):
            cache[path] = _Reader(namespaces._LITERAL.sub(" ", code)).read()
        else:
            # mutation-ok[take-branch]: a text with no `::` spells nothing, so the test only saves the read
            spelled = _Reader(comments.unquoted(path, code)).read().spelled if "::" in code else {}
            cache[path] = _File("", namespaces=set(namespaces.declared(path, code)), spelled=spelled)
    return cache[path]


@dataclass
class _Type:
    """A scope the tree declares as a type: the files that hold each member, and why the tree may not show them all."""

    declared: list[str] = field(default_factory=list)
    body: dict[str, list[str]] = field(default_factory=dict)  # each word of a body -> the files of those bodies
    spelled: dict[str, list[str]] = field(default_factory=dict)  # each `m` of an `S::m` -> the files that spell it
    doubt: str = ""


def _enum_lists(body: str) -> list[str]:
    """What each ``{`` an ``enum`` opens in ``body`` holds, up to the first ``}``."""
    parts = body.split("{")
    heads = [head[head.rfind(";") + 1:] for head in parts[:-1]]
    # mutation-ok[flip-bool]: heads has one item per part after the first, so strict=True never differs
    return [after.split("}")[0] for head, after in zip(heads, parts[1:], strict=True) if "(" not in head and _ENUM_WORD.search(head)]


def _may_declare(name: str, body: str, enum: bool) -> bool:
    """Whether an include or a macro of ``body`` may declare a member. ``RGB(int)`` in ``struct RGB`` is its constructor, not in an enum."""
    if enum:
        return _ENUM_MAY_DECLARE.search(body) is not None
    return any(m[1] != name for m in _MAY_DECLARE.finditer(body)) or any(map(_ENUM_MAY_DECLARE.search, _enum_lists(body)))


def _doubt(name: str, path: str, file: _File) -> str:
    """Why the bodies of ``name`` in ``path`` may not show every member; empty when they do."""
    if name in file.based:
        return f"its base clause in {path} may bring it in"
    if any(_may_declare(name, file.text[a:b], enum) for a, b, enum in file.bodies[name]):
        return f"its body in {path} holds an #include or a macro that may declare it"
    return f"the braces of {path} do not balance, so its body may be longer" if file.unbalanced else ""


def _type(scan: Scan, name: str) -> _Type | None:
    """The type ``name`` of the tree, read once per scan; ``None`` when no C or C++ file declares it, or when ``name`` is a namespace or a Rust scope too."""
    cache: dict[str, _Type | None] = scan.cached("cxx_types", dict)
    if name not in cache:
        cache[name] = _build(name, [(p, _read(scan, p)) for p in scan.corpus().holders.get(name, ())])
    return cache[name]


def _build(name: str, files: list[tuple[str, _File]]) -> _Type | None:
    if any(name in f.namespaces for _, f in files):
        return None
    bodies = [(p, f) for p, f in files if name in f.bodies]
    out = _Type([p for p, _ in bodies] or [p for p, f in files if name in f.forward])
    if not out.declared:
        return None
    for path, file in bodies:
        for word in set().union(*(re.findall(_word_pattern(file.text), file.text[a:b]) for a, b, _ in file.bodies[name])):
            out.body.setdefault(word, []).append(path)
    out.body[name] = out.declared  # its constructor may be implicit
    for path, file in files:
        for word in file.spelled.get(name, ()):
            out.spelled.setdefault(word, []).append(path)
    out.doubt = next(filter(None, (_doubt(name, p, f) for p, f in bodies)), "") if bodies else f"{out.declared[0]} only declares the type forward"
    return out


def verdict(scan: Scan, name: str, pick: Callable[[Collection[str]], str | None]) -> tuple[str, str] | None:
    """``(status, why)`` of ``a::b`` when the segment before the last is a type of the tree and ``pick`` finds a word of the
    tree's code, or no word at all (only a pattern: a plain name comes here when the tree has its word); ``None`` otherwise, and the
    caller's check of the whole tree stands.

    ``ok`` when ``pick`` finds a word of a body of the type, or an ``S::m`` some code spells; else ``unresolved`` when the member
    may come from elsewhere (a base clause, a type never defined here, an include or a macro in the body), else ``fail``. A name
    of three or more segments whose first the tree declares no scope is another library's (``sycl::queue::submit``)."""
    segs = name.split("::")
    if len(segs) < 2 or (len(segs) > 2 and segs[0] not in scan.corpus().namespaces):
        return None
    holders = scan.corpus().holders
    word = pick(holders.keys())
    if word is None and pick(scan.corpus().every):
        return None  # only a comment has a match
    owner = _type(scan, segs[-2])
    if owner is None:
        return None
    declared = ", ".join(owner.declared[:3])
    if word is None:
        return "fail", f"`{name}` not found in tracked non-doc files {OF_TYPE}{segs[-2]}` ({declared}) (no word matches it)"
    for held in (owner.body, owner.spelled):
        if found := pick(held.keys()):
            if "*" not in name:
                return "ok", f"`{found}` in {', '.join(held[found][:3])}"
            reads = "reads as a pointer to" if name.endswith(f"{found}*") else "matches"
            return "ok", f"`{name}` {reads} `{found}` in {held[found][0]}"
    shown, it = (f"`{name}`", f"`{word}`") if "*" in name else (f"`{word}`", "it")
    if owner.doubt:
        return "unresolved", f"{shown} is in no body {OF_TYPE}{segs[-2]}`; {owner.doubt}"
    return "fail", (f"{shown} not found in tracked non-doc files {OF_TYPE}{segs[-2]}` ({declared}); "
                    f"{it} is in {', '.join(holders[word][:3])}, outside the type")
