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
from fnmatch import fnmatchcase
from typing import Any

from dokimi.brace_alternatives import expand as expand_braces

from .transcript import relative_path

_MAGIC = {"*": "\ue000", "?": "\ue001", "[": "\ue002", "{": "\ue003", ",": "\ue004", "}": "\ue005"}
_UNMARK = {v: k for k, v in _MAGIC.items()}
_COMMA_BRACE = re.compile(r"\{[^\s{}'\"\\$`]*,[^\s{}'\"\\$`]*\}")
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
        elif _RANGE_BRACE.match(part, i):
            return None
        elif (brace := _COMMA_BRACE.match(part, i)) is not None:
            out.append("".join(_MAGIC.get(c, c) for c in brace.group()))
            i = brace.end()
            continue
        elif ch in "*?[":
            out.append(_MAGIC[ch])
            i += 1
            continue
        out.append(part[i:i + step])
        i += step
    marked = "".join(out)
    try:
        return shlex.split(marked) if any(c in _UNMARK for c in marked) else None
    except ValueError:
        return None


def is_glob(word: str) -> bool:
    """Whether a word of :func:`glob_words` has an unquoted glob character."""
    return any(c in _UNMARK for c in word)


def pattern(word: str) -> str:
    """A word of :func:`glob_words` as a pattern of :func:`shell_glob_matches`: its quoted ``*``, ``?`` and ``[`` are literal."""
    return "".join(_UNMARK[c] if c in _UNMARK else f"[{c}]" if c in "*?[" else c for c in word)


def glob_matches(pattern: str, path: str) -> bool:
    """``pattern`` as a shell reads an unquoted glob: ``*``, ``?`` and ``[...]`` match inside one path part and never
    a ``/`` or a leading ``.``."""
    parts, names = pattern.split("/"), path.split("/")
    return len(parts) == len(names) and all(
        fnmatchcase(name, part) and not (name.startswith(".") and not part.startswith("."))
        for part, name in zip(parts, names, strict=True))  # mutation-ok[flip-bool]: the lengths are equal, compared just before


def shell_glob_matches(pattern: str, path: str) -> bool:
    """:func:`glob_matches` after the comma braces of ``pattern`` are expanded, as the shell expands them first
    (``.claude/skills/x/{SKILL,README}.md``)."""
    return any(glob_matches(alt, path) for alt in expand_braces(pattern) or [pattern])


def globbed_field(globbed: list[str], workdir: str | None) -> dict[str, Any]:
    """The ``globbed`` field of a command event: its printers' glob operands as workspace paths; none without any."""
    return {"globbed": [relative_path(p, workdir) for p in globbed]} if globbed else {}
