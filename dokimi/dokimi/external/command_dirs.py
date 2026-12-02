# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The directory a shell script is in at each offset, so an ``npx`` is matched to the install that provides it."""

from __future__ import annotations

import bisect
import posixpath
import re
import shlex

from . import command_shell


def join_dir(here: str, target: str) -> str:
    """``target`` below ``here``; a literal relative name starting with ``$`` or ``~`` keeps its ``./``."""
    moved = posixpath.normpath(posixpath.join(here, target))
    return "./" + moved if moved.startswith(("~", "$")) and not here.startswith(("~", "$")) else moved


_BLOCK_PATTERN = re.escape(command_shell.BLOCK_END)
CD = re.compile(rf"""[()]|(?:\A|(?<=\s))#[^\n{_BLOCK_PATTERN}]*|'[^'{_BLOCK_PATTERN}]*'|"[^"{_BLOCK_PATTERN}]*"|(?:\A|(?<=[\n;&|({{])|(?<=\bthen)|(?<=\bdo)|(?<=\belse))[ \t]*(cd|pushd|popd)(?![^\s;&|()])(?:[ \t]+((?:"[^"]*"|'[^']*'|\\.|[^\s;&|'"()\\])+))?""")


def _moved(here: str | None, word: str | None) -> str | None:
    """``here`` after ``cd word``: ``~`` for a bare ``cd``, None where this cannot follow (``-``, or ``..`` out of a
    ``$VAR`` directory). ``cd $VAR`` is followed as that name, so an install and an ``npx`` after it meet."""
    if word is None:
        return "~"
    try:
        target = shlex.split(word)[0]
    except (ValueError, IndexError):  # an unbalanced quote: the word as written
        target = word
    if target.startswith(("~", "$")) and word.startswith(("~", "$", '"$')):
        return target  # an unquoted variable or ``~`` replaces ``here``
    if target.startswith("/"):
        return posixpath.normpath(target)
    if target == "-" or here is None or (here.startswith(("~", "$")) and target.startswith("..")):
        return None
    return join_dir(here, target)  # a literal directory named ``$X`` is not a symbolic root


SHELL_C = re.compile(rf"""(\b(?:ba|z|da|k)?sh[ \t]+-\w*c[ \t]+)(['"])([^'"{_BLOCK_PATTERN}]*)\2""")


def _step(here: str | None, pushed: list[str | None], command: str, word: str | None) -> str | None:
    """``here`` after one ``cd``, ``pushd`` or ``popd``; ``pushed`` is ``pushd``'s stack. An option (``pushd -n``) or
    ``+N`` makes the directory unknown, as a bare ``pushd`` does."""
    if command == "pushd":
        pushed.append(here)
    if command == "popd":
        here = pushed.pop() if pushed else None
        return None if word else here
    if command == "pushd" and (word is None or word.startswith(("-", "+"))):
        return None
    return _moved(here, word)


def cwds(code: str) -> tuple[list[int], list[str | None]]:
    """The directory in force after each ``cd``, ``pushd`` and ``popd`` of ``code``, read once: ``dirs[i]`` holds from
    ``ends[i - 1]`` on, and ``dirs[0]`` is the start. Only a command that starts a command counts, so
    ``message="cd tools"`` and a ``#`` comment are data; a quote ends with its block, not its line. A subshell's
    ``cd`` and ``pushd`` end at its ``)``, and so do those of the program of ``sh -c '...'``, which is read as one.
    A ``)`` or a ``cd`` to an absolute, ``~`` or ``$VAR`` target makes an unknown directory known."""
    # Inline spans share a directory but never share an open quote, like fenced blocks.
    code = code.replace(command_shell.SPAN_END, command_shell.BLOCK_END)
    code = SHELL_C.sub(r"\1(\3)", code)  # same length: the quotes become the subshell's parentheses
    ends: list[int] = []
    dirs: list[str | None] = ["."]
    saved: list[tuple[str | None, list[str | None]]] = []  # the directory and ``pushd`` stack at each ``(``
    pushed: list[str | None] = []  # ``pushd``'s stack
    here: str | None = "."
    for m in CD.finditer(code):
        if m.group(0) == "(":
            saved.append((here, list(pushed)))
        elif m.group(0) == ")":
            here, pushed = saved.pop() if saved else (here, pushed)
        elif m.group(1):
            here = _step(here, pushed, m.group(1), m.group(2))
        else:
            continue  # a quoted string or a comment
        ends.append(m.end())
        dirs.append(here)
    return ends, dirs


def cwd_at(track: tuple[list[int], list[str | None]], offset: int) -> str | None:
    """The directory in force at ``offset``, from the ``cwds`` of the code."""
    ends, dirs = track
    return dirs[bisect.bisect_right(ends, offset)]


def _root(path: str) -> str | None:
    return path.split("/")[0] if path.startswith(("~", "$")) else None


def _within(here: str, where: str | None) -> bool:
    """Whether ``here`` is ``where`` or below it: ``npx`` finds ``node_modules/.bin`` of an ancestor directory."""
    if where is None or posixpath.isabs(here) != posixpath.isabs(where):
        return False
    if _root(here) != _root(where):  # ``$VAR`` and ``~`` name places a literal relative path is not under
        return False
    rel = posixpath.relpath(here, where)
    return rel != ".." and not rel.startswith("../")  # a name like ``..src`` is a child


def provided(track: tuple[list[int], list[str | None]], npx: re.Match, installs: list) -> set[str]:
    """The packages an earlier install put where this ``npx`` runs: in the same directory, or in one an earlier
    ``--prefix``/``--dir``/``-C`` install named; a directory below it finds it too."""
    here = cwd_at(track, npx.start())
    return {n for end, where, names in installs if here is not None and end <= npx.start() and _within(here, where)
            for n in names}
