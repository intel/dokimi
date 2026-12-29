# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shell functions a script defines, for :func:`~dokimi.repos.shell_walk.shell_walk`: a call of one runs the function,
not the command of its name (``cat() { echo hi; }; cat a`` reads nothing), and a call of one whose body names a
directory builtin may move the shell, as an ``eval`` may, so the walker loses the directory there."""

from __future__ import annotations

import re

from dokimi.text_spans import quote_after

from .shell_words import _DIRS, _runs_dir, _unquote, _unquoted

Functions = dict[str, frozenset[str]]  # a function's name -> the words of its body

# quoted text and escapes: no syntax, masked; a comment (a ``#`` starting a word, to the line's end) is blanked
_MASK = re.compile(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|(?<![^\s;&|()])#[^\n]*", re.S)
# ``f() {`` or ``function f {`` (``function f() {``), where a command may start, the ``{`` on a later line too, past
# blank lines and comments (``f()\n# c\n{``); group 1 or 2 is the name
_DEF = re.compile(r"(?<![^\s;&|(){}])(?:function\s+([^\s(){};&|<>]+)(?:\s*\(\s*\))?|([^\s(){};&|<>=$`]+)\s*\(\s*\))"
                  r"\s*\{(?=\s|$)")
# ``f() ( ... )`` or ``function f ( ... )`` (no ``()`` after the name: bash takes the ``(`` as the body's), whose body
# runs in a subshell; ``function f() (`` matches at ``f``; group 1 or 2 is the name
_SUBSHELL_DEF = re.compile(r"(?<![^\s;&|(){}])(?:function\s+([^\s(){};&|<>]+)\s*\((?!\s*\))"
                           r"|([^\s(){};&|<>=$`]+)\s*\(\s*\)\s*\()")
# a brace group's ``{`` or ``}`` as a word; the ``{}`` of ``find -exec cmd {} +`` or ``xargs -I{}`` is neither
_BRACE = re.compile(r"(?<![^\s;&|(){}])\{(?=\s|$)|(?<![^\s;&|()}])\}(?=[\s;&|)]|$)")
_BREAK = re.compile(r"[\s;&|()<>`{}$]+")
_COMMAND_END = re.compile(r"[;&|()`{}\n]")  # where a command of a body ends, outside quotes: the next one may start
_CHANGERS = frozenset({"set", "eval", "source"})  # a body naming one may change a variable it does not name
_SOURCES = frozenset({"source", "."})  # named by a body only as a command's word


GROUP_OPEN = re.compile(r"(?:^|[\s;&|(])\{(?=\s|$)")  # a brace group opens: ``{`` as a word
GROUP_CLOSE = re.compile(r"(?:^|\s)\}(?=\s|$|[;&|])")
_FUNCTION_HEAD = re.compile(r"\s*(?:function\s+[^\s(){}]+(?:\s*\(\s*\))?|[^\s(){}=$`]+\s*\(\s*\))\s*")  # ``f()``, ``function f``
_FUNCTION_DEF = re.compile(_FUNCTION_HEAD.pattern + r"\{(?=\s|$)")  # a definition opening its body: ``f() {``, ``function f {``
# ``f() (`` or ``function f (`` (no ``()``: bash takes the ``(`` as the body's), a definition whose body is a subshell
_SUBSHELL_HEAD = re.compile(r"\s*(?:function\s+)?[^\s(){}=$`]+\s*\(\s*\)\s*\(|\s*function\s+[^\s(){}]+\s*\((?!\s*\))")
_COMMAND_LEAD = re.compile(r"(?:[\s(]|(?:do|then|else|if|elif|while|until|time|!)(?=\s))*")
_LEADING_BRACE = re.compile(r"\s*([{}])(?=\s|$|[;)&|<>])")
_OPEN_BRACE = re.compile(r"\{(?=\s|$)")
_OPEN_SUBSHELL = re.compile(r"\s*\(")


class FunctionDefinition:
    """Tracks shell parts inside a function definition, which runs no commands."""

    def __init__(self) -> None:
        self.depth = 0
        self.head = False
        self.subshell = 0

    def contains(self, text: str, paren_balance: int = 0) -> bool:
        head, self.head = self.head, False
        if self.subshell or (not self.depth and _SUBSHELL_HEAD.match(text)):
            self.subshell = max(0, self.subshell + paren_balance)
            return True
        if not self.depth and not _FUNCTION_DEF.match(text) and not (head and GROUP_OPEN.match(text)):
            self.head = bool(_FUNCTION_HEAD.fullmatch(text))
            return self.head
        self.depth = max(self.depth + len(GROUP_OPEN.findall(text)) - len(GROUP_CLOSE.findall(text)), 0)
        return True


class FunctionBody:
    """Track a definition in shell parts split at list and pipeline operators."""

    def __init__(self) -> None:
        self.depth = 0
        self.head = False
        self.subshell = ""

    def contains(self, text: str) -> bool:
        head, self.head = self.head, False
        if self.subshell:
            self.subshell, _ = quote_after(text, 0, len(text), self.subshell)
            return True
        if not head:
            text = _definition_start(text, bool(self.depth))
        subshell = (_OPEN_SUBSHELL if head else _SUBSHELL_HEAD).match(text)
        if not self.depth and subshell:
            self.subshell, _ = quote_after(text, subshell.end(), len(text), "(")
            return True
        definition = _FUNCTION_DEF.match(text)
        if not self.depth and not definition and not (head and GROUP_OPEN.match(text)):
            self.head = bool(_FUNCTION_HEAD.fullmatch(text))
            return self.head
        self.depth = max(self.depth + _brace_delta(text, definition.end() - 1 if definition else 0), 0)
        return True


def _definition_start(text: str, inside_body: bool) -> str:
    """Skip command prefixes and, before a definition, any enclosing brace group."""
    at = 0
    while lead := _COMMAND_LEAD.match(text, at):
        at = lead.end()
        if inside_body or not _OPEN_BRACE.match(text, at):
            break
        at += 1
    return text[at:]


def _brace_delta(text: str, at: int) -> int:
    """Count braces at command starts, stopping before command words and their operands."""
    delta = 0
    while brace := _LEADING_BRACE.match(text, at):
        delta += 1 if brace[1] == "{" else -1
        at = brace.end()
        at = _after_body_prefix(text, at)
    return delta


def _after_body_prefix(text: str, at: int) -> int:
    lead = _COMMAND_LEAD.match(text, at)
    if lead and (nested := _FUNCTION_DEF.match(text, lead.end())):
        return nested.end() - 1
    return lead.end() if lead else at


def track_bodies(bodies: list[bool], part: str) -> None:
    """Track open if/loop constructs. True means its conditional body has begun."""
    for word in part.split():
        if word in ("if", "while", "until", "for", "select"):
            bodies.append(False)
        elif word in ("then", "do") and bodies:
            bodies[-1] = True
        elif word in ("fi", "done") and bodies:
            bodies.pop()
        elif word not in ("else", "elif", "!", "{", "time"):
            break

def define(known: Functions, script: str) -> frozenset[str]:
    """Add the functions ``script`` defines (``f() { ...; }``, ``function f { ...; }``) to ``known``, and return the
    names in ``known`` whose call may move the shell: the body names a directory builtin, or a function that does
    (``g() { f; }``), as any word (``case x in a) cd sub;; esac`` too); ``source`` and ``.`` only as a command's word, not
    of a virtualenv's activate (``git add .`` names none). A body in parentheses (``f() ( cd sub )``,
    ``function f ( cd sub )``) runs in a subshell: its name is known, so a call of it is no read, but it moves nothing. A definition is found
    anywhere outside quotes, in a subshell or never run too, and a name defined again keeps what each definition
    named: both drop reads only. Linear in the script: each body's own text is read once."""
    masked = _MASK.sub(lambda m: (" " if m.group()[0] == "#" else "q") * len(m.group()), script)
    for name, spans in _bodies(script, masked).items():
        own = _words("\n".join(script[s:e] for s, e in spans), "\n".join(masked[s:e] for s, e in spans))
        known[name] = known.get(name, frozenset()) | own
    for m in _SUBSHELL_DEF.finditer(masked):
        name = _name(script, m)
        known[name] = known.get(name, frozenset())
    callers: dict[str, set[str]] = {}
    for name, words in known.items():
        for called in known.keys() & words:
            callers.setdefault(called, set()).add(name)
    movers = {n for n, words in known.items() if words & _DIRS}
    todo = list(movers)
    while todo:  # a caller of a mover is one; each name is taken once
        for name in callers.get(todo.pop(), set()) - movers:
            movers.add(name)
            todo.append(name)
    return frozenset(movers)


def may_change_posix(name: str, known: Functions) -> bool:
    """Whether a call of the function ``name`` may change ``POSIXLY_CORRECT`` in the calling shell: its body, or that of a
    function it names (``g() { f; }``), has a word that starts with the variable's name, or is ``set``, ``eval`` or
    ``source`` (which may export it, or run what does)."""
    seen, todo = {name}, [name]
    while todo:
        body = known.get(todo.pop(), frozenset())
        if any(w.startswith("POSIXLY_CORRECT") or w in _CHANGERS for w in body):
            return True
        for called in (known.keys() & body) - seen:
            seen.add(called)
            todo.append(called)
    return False


def _name(script: str, m: re.Match[str]) -> str:
    """The name a definition's match gives (group 1 or 2), unquoted as a call's command word is (``"f"`` is ``f``)."""
    start, end = m.span(1) if m.group(1) else m.span(2)
    return _unquote(script[start:end]) or script[start:end]


def _bodies(script: str, masked: str) -> dict[str, list[tuple[int, int]]]:
    """The spans of each brace function's own body text, in one pass over the braces: a body nested in it is its own,
    but its head (``g() {``) stays in the outer's, which so names ``g``; a body never closed runs to the end."""
    opens = {m.end() - 1: _name(script, m) for m in _DEF.finditer(masked)}  # a body's ``{`` -> its function
    spans: dict[str, list[tuple[int, int]]] = {name: [] for name in opens.values()}
    stack: list[str | None] = []  # per open brace, the innermost function it is in
    last = 0
    for at in sorted({m.start() for m in _BRACE.finditer(masked)} | opens.keys()):
        if stack and stack[-1] is not None:
            spans[stack[-1]].append((last, at))
        if masked[at] == "{":
            stack.append(opens.get(at, stack[-1] if stack else None))
        elif stack:
            stack.pop()
        last = at + 1
    if stack and stack[-1] is not None:
        spans[stack[-1]].append((last, len(masked)))
    return spans


def _words(body: str, masked: str) -> frozenset[str]:
    """The words of a function's body, unquoted (``"cd"``, ``\\cd``: ``cd``), split at blanks and shell syntax; ``source``
    and ``.`` only as a command's word (:func:`~dokimi.repos.shell_words._runs_dir`), so neither ``find . -name x`` nor
    ``source .venv/bin/activate`` names one. ``masked`` is the body with its quoted text masked, where commands end."""
    ends = [m.start() for m in _COMMAND_END.finditer(masked)]
    sourced = {"source" for start, end in zip([0, *(e + 1 for e in ends)], [*ends, len(body)], strict=True)
               if _runs_dir(body[start:end], _SOURCES)}
    return frozenset(_unquoted([w for w in _BREAK.split(body) if w])) - _SOURCES | sourced
