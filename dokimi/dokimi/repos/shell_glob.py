# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The glob words a shell command names, and how a shell matches one to a path (contract §4.1, ``globbed``).

:func:`glob_words` splits a command part whose only expansion is a pathname or comma-brace glob, marking each unquoted
``*``, ``?``, ``[`` and comma brace, for :mod:`~dokimi.repos.shell_walk`, which hands the glob operands of a printing
command over as :class:`Globbed` paths. :func:`glob_matches` and :func:`shell_glob_matches` read such a pattern as the
shell does; :func:`dokimi.repos.arms.skill_usage` and :mod:`~dokimi.repos.static_findings` match installed skill files with them.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
from typing import Any

from dokimi.brace_alternatives import expand as expand_braces

from .event_format import followed_path
from .transcript import relative_path

MAX_BRACE_ALTERNATIVES = 256  # a comma brace spells more than the 16 of dokimi.brace_alternatives: ``{a,b,...}`` of 17 skills
_POSIX = {  # the POSIX classes of a bracket in the C locale, as the ranges of a class (no ``/``: a name has none)
    "alpha": "a-zA-Z", "upper": "A-Z", "lower": "a-z", "digit": "0-9", "alnum": "a-zA-Z0-9", "xdigit": "0-9A-Fa-f",
    "blank": " \t", "space": " \t\n\r\f\v", "cntrl": "\x00-\x1f\x7f", "punct": "\"-.:-@[-`{-~!", "print": " -~", "graph": "\"-~!"}
_POSIX_NAME = "(?:" + "|".join(_POSIX) + ")"
_POSIX_RAW = re.compile(rf"\[:({_POSIX_NAME}):\]")  # ``[:upper:]`` inside a class
_CLASS = re.compile(rf"\[[!^]?\]?(?:\[:{_POSIX_NAME}:\]|[^\]])*\]")  # a bracket class, whole: a ``[^`` inside one is no negation
_MARKED_CLASS = re.compile(rf"[!^]?\]?(?:\ue002:{_POSIX_NAME}:\]|[^\]])*\]")  # the rest of a class that an unquoted ``[`` of :func:`glob_words` opens
_WILD = re.compile(r"[*?\[{]")
_OPEN, _CLOSE = "\ue006", "\ue007"  # a literal brace, out of the way of the brace expansion
_MAGIC = {"*": "\ue000", "?": "\ue001", "[": "\ue002", "{": "\ue003", ",": "\ue004", "}": "\ue005"}
_UNMARK = {v: k for k, v in _MAGIC.items()}
_QUOTED = {"-": "\ue008", "!": "\ue009", "^": "\ue00a", "]": "\ue00b"}  # a quoted or escaped character that a class reads as syntax
_LITERAL = {v: k for k, v in _QUOTED.items()}
_UNQUOTE = str.maketrans(_LITERAL)
_RANGE_BRACE = re.compile(r"\{[^\s{}]*\.\.[^\s{}]*\}")  # ``{1..3}``: its words are not known here


class Globbed(str):
    """A glob operand of a printing command, resolved against the directory the walker tracks: no read, as its files are
    not known, but a pattern a reader that knows some of the workspace's files can match (:func:`shell_glob_matches`)."""


def glob_words(part: str) -> list[str] | None:
    """The words of ``part`` with each unquoted ``*``, ``?``, ``[`` and the braces and commas of an unquoted comma brace
    marked (:func:`is_glob`, :func:`pattern`); None when it has none, or has an expansion (``$``, a backtick), a pipe or a
    redirect outside single quotes, a range brace (``{1..3}``), or cannot be split."""
    out, quote, i = [], "", 0
    while i < len(part):
        ch, step = part[i], 1
        if quote == "'" or (quote == '"' and ch not in "$`\\"):
            quote = "" if ch == quote else quote
        elif ch == "\\":  # an escaped character is literal: in double quotes too, a ``\\*`` is no glob
            step = 2
        elif ch in "$`" or (not quote and ch in "|<>"):
            return None
        elif ch in "'\"":
            quote = ch
        elif _holds_range_brace(part, i):
            return None
        elif (end := _comma_brace_end(part, i)) is not None:
            out.append("".join(_MAGIC.get(c, c) for c in part[i:end]))
            i = end
            continue
        elif ch in "*?[":
            out.append(_MAGIC[ch])
            i += 1
            continue
        out.append(_literal(part, i, step, quote))
        i += step
    marked = "".join(out)
    try:
        words = shlex.split(marked) if any(c in _UNMARK for c in marked) else None
    except ValueError:
        return None
    return None if words is None else [w if is_glob(w) else w.translate(_UNQUOTE) for w in words]


def _literal(part: str, i: int, step: int, quote: str) -> str:
    """What the literal ``part[i:i + step]`` adds to the marked command: a quoted or escaped ``-``, ``]``, ``!`` or ``^``
    as its mark (a class must not read it as syntax), anything else as written."""
    if step == 2:
        return _QUOTED[part[i + 1]] if not quote and part[i + 1:i + 2] in _QUOTED else part[i:i + 2]
    return _QUOTED.get(part[i], part[i]) if quote else part[i]


def _holds_range_brace(part: str, start: int) -> bool:
    """Whether a range brace (``{1..3}``) opens at ``part[start]``, or inside the comma brace that does (``{x,{1..3}}``)."""
    if _RANGE_BRACE.match(part, start):
        return True
    end = _comma_brace_end(part, start)
    return end is not None and _RANGE_BRACE.search(part, start + 1, end) is not None


def _comma_brace_end(part: str, start: int) -> int | None:
    """Where the comma brace that opens at ``part[start]`` ends, nested braces included (``{x,{y,z}}``); None when it
    is no comma brace: no comma of its own at its top level, no closing brace, or a space, quote, ``\\``, ``$`` or backtick in it."""
    if part[start] != "{":
        return None
    depth, comma = 0, False
    for at in range(start, len(part)):
        ch = part[at]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return at + 1 if comma else None
        elif ch == "," and depth == 1:
            comma = True
        elif ch.isspace() or ch in "'\"\\$`":
            return None
    return None


def is_glob(word: str) -> bool:
    """Whether a word of :func:`glob_words` has an unquoted glob character."""
    return any(c in _UNMARK for c in word)


def pattern(word: str) -> str:
    """A word of :func:`glob_words` as a pattern of :func:`shell_glob_matches`: its quoted ``*``, ``?``, ``[``, ``{`` and
    ``}`` are literal, as is a brace that is no comma brace; inside a bracket class (``[S"?"]KILL.md``) a quoted one is
    a member of it as it stands, not a nested class."""
    out, at = [], 0
    while at < len(word):
        c = word[at]
        if c == "\ue002" and (closed := _MARKED_CLASS.match(word, at + 1)):
            out.append(_class(closed.group()))
            at = closed.end()
            continue
        out.append(_UNMARK[c] if c in _UNMARK else f"[{c}]" if c in "*?[{}" else _LITERAL.get(c, c))
        at += 1
    return "".join(out)


def _class(marked: str) -> str:
    """The class a marked ``[`` opens, from the text after it through its ``]``, as one :func:`~fnmatch.fnmatchcase` reads
    it: a quoted or escaped ``]``, ``^``, ``!`` and ``-`` are members, moved where they are no syntax (``]`` first, ``-`` last,
    the others after a member); a POSIX class (``[:upper:]``) stays as written, for :func:`glob_matches`."""
    inner = marked[:-1]
    neg = inner[:1] if inner[:1] in ("!", "^") else ""
    quoted, rest = "", []
    for c in inner[len(neg):]:
        if c in _LITERAL:
            quoted += _LITERAL[c]
        else:
            rest.append(_UNMARK.get(c, c))
    lead, tail = "]" * ("]" in quoted), "".join(c for c in "^!" if c in quoted) + "-" * ("-" in quoted)
    if not (neg or lead or rest):
        tail = tail[::-1] if tail.endswith("-") else tail  # a hyphen first is no range, and hides a ``!`` from the negation
        return tail if len(tail) == 1 and tail != "-" else f"[{tail}]"
    return f"[{neg}{lead}{''.join(rest)}{tail}]"


def glob_matches(pattern: str, path: str) -> bool:
    """``pattern`` as a shell reads an unquoted glob: ``*``, ``?`` and ``[...]`` match inside one path part and never
    a ``/`` or a leading ``.``; ``[^...]`` negates a class as ``[!...]`` does, and a POSIX class (``[[:upper:]]``) is its
    ranges in the C locale."""
    parts, names = pattern.split("/"), path.split("/")
    return len(parts) == len(names) and all(
        fnmatchcase(name, _CLASS.sub(_negated, part)) and not (name.startswith(".") and not part.startswith("."))
        for part, name in zip(parts, names, strict=True))  # mutation-ok[flip-bool]: the lengths are equal, compared just before


def _negated(match: re.Match[str]) -> str:
    """A bracket class with Bash's ``^`` negation as the ``!`` of :func:`~fnmatch.fnmatchcase`, and its POSIX classes as ranges."""
    text = _POSIX_RAW.sub(lambda m: _POSIX[m.group(1)], match.group())
    return "[!" + text[2:] if text.startswith("[^") else text


def shell_glob_matches(pattern: str, path: str, resolve: Callable[[str], str | None] | None = None) -> bool:
    """:func:`glob_matches` after the comma braces of ``pattern`` are expanded, as the shell expands them first
    (``.claude/skills/x/{SKILL,README}.md``, up to :data:`MAX_BRACE_ALTERNATIVES` alternatives, a quoted brace staying literal),
    and the ``..`` of its literal directories followed (with the workspace's ``resolve`` for links)."""
    return any(glob_matches(alt, path) for alt in _alternatives(pattern, resolve))


def shell_glob_listed(pattern: str, paths: Iterable[str], resolve: Callable[[str], str | None] | None = None) -> list[str]:
    """The ``paths`` that :func:`shell_glob_matches` accepts, in the order the shell lists them: the alternatives of a
    comma brace in the order written (``{y,x}`` lists y's files first), each alternative's matches in the order of ``paths``."""
    listed: list[str] = []
    for alt in _alternatives(pattern, resolve):
        listed += [p for p in paths if p not in listed and glob_matches(alt, p)]
    return listed


def _alternatives(pattern: str, resolve: Callable[[str], str | None] | None) -> list[str]:
    """The patterns ``pattern`` spells once its comma braces are expanded, in order (a quoted brace stays literal)."""
    hidden = _followed(pattern, resolve).replace("[{]", _OPEN).replace("[}]", _CLOSE)
    return [alt.replace(_OPEN, "[{]").replace(_CLOSE, "[}]") for alt in expand_braces(hidden, MAX_BRACE_ALTERNATIVES) or [hidden]]


def _followed(pattern: str, resolve: Callable[[str], str | None] | None) -> str:
    """``pattern`` with the ``..`` among its leading literal directories followed (:func:`~dokimi.repos.event_format.followed_path`:
    ``.claude/skills/x/../x/*`` is ``.claude/skills/x/*``); one after a glob part, or a pattern leaving the workspace, is kept."""
    parts = pattern.split("/")
    literal = next((n for n, part in enumerate(parts) if _WILD.search(part)), len(parts))
    if ".." not in parts[:literal] or parts[0] == "":
        return pattern
    head = followed_path("/".join([*parts[:literal], "_"]), resolve).removesuffix("_")
    return head + "/".join(parts[literal:]) if literal < len(parts) else head.rstrip("/")


def globbed_field(globbed: list[str], workdir: str | None) -> dict[str, Any]:
    """The ``globbed`` field of a command event: its printers' glob operands as workspace paths; none without any."""
    return {"globbed": [relative_path(p, workdir) for p in globbed]} if globbed else {}
