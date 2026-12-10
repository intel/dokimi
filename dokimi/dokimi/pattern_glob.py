# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Expand a path pattern a user gives like ``glob.glob(pattern, recursive=True)``, but raise the OSError of a directory
the pattern has to list instead of skipping it, so a command never runs on a smaller set than the tree holds."""

from __future__ import annotations

import errno
import fnmatch
import functools
import os
import re
import stat
from collections.abc import Callable, Iterator

from dokimi.brace_alternatives import expand as expand_braces, pairs as brace_pairs, too_deep

_MAGIC = re.compile(r"[*?\[]")
_STAR = "\0"  # a path holds no NUL: a brace past the cap becomes this, a single-segment wildcard
#: Errors of a path that is not there (or not a directory, or a link that loops): ``glob`` lists nothing for it too.
_ABSENT = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG})


def has_magic(text: str) -> bool:
    """True when ``text`` holds a character ``glob`` reads as a wildcard."""
    return _MAGIC.search(text) is not None


def _names(directory: str, dironly: bool, keep: Callable[[str], bool]) -> list[str]:
    """The names in ``directory`` that ``keep`` accepts (directories only when ``dironly``, a link to one counted):
    a name ``keep`` drops is not looked at, so a link the pattern leaves out never raises. A directory that is not
    there lists nothing, as for ``glob``; one that cannot be listed raises its OSError."""
    try:
        with os.scandir(directory or os.curdir) as entries:
            return [entry.name for entry in entries if keep(entry.name) and (not dironly or _is_dir(entry))]
    except OSError as exc:
        if exc.errno in _ABSENT:
            return []
        raise


def _is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError as exc:
        if exc.errno in _ABSENT:
            return False
        raise


def _isdir(path: str) -> bool:
    """True for a directory or a link to one. A path that is not there is no directory; one that cannot be looked at
    (a link into a directory the user cannot search) raises its OSError."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except OSError as exc:
        if exc.errno in _ABSENT:
            return False
        raise


def _lexists(path: str) -> bool:
    """True when ``path`` is there, a broken link included. A path that is not there is False; one that cannot be
    looked at (a directory on the way that the user cannot search) raises its OSError."""
    try:
        os.lstat(path)
    except OSError as exc:
        if exc.errno in _ABSENT:
            return False
        raise
    return True


def _below(directory: str, dironly: bool) -> Iterator[str]:
    """Every name below ``directory``, as paths relative to it, hidden names and what is under them left out."""
    for name in _names(directory, dironly, lambda name: not name.startswith(".")):
        yield name
        path = os.path.join(directory, name) if directory else name
        if _isdir(path):
            for rest in _below(path, dironly):
                yield os.path.join(name, rest)


def _literal(pattern: str, dirname: str, basename: str) -> Iterator[str]:
    if basename:
        if os.path.lexists(pattern):
            yield pattern
    elif os.path.isdir(dirname):  # a trailing slash: only a directory
        yield pattern


def _expand(pattern: str, dironly: bool) -> Iterator[str]:
    dirname, basename = os.path.split(pattern)
    if not has_magic(pattern):
        yield from _literal(pattern, dirname, basename)
        return
    if not dirname:
        if basename == "**":
            if dironly:  # a leading ``**/`` also matches no directory at all
                yield ""
            yield from _below("", dironly)
        else:
            yield from _matching("", basename, dironly)
        return
    if dirname != pattern and has_magic(dirname):
        dirs = list(_expand(dirname, True))
    else:
        dirs = [dirname]
    for directory in dirs:
        for name in _in_directory(directory, basename, dironly):
            yield os.path.join(directory, name)


def _in_directory(directory: str, basename: str, dironly: bool) -> list[str]:
    """The names in ``directory`` that the last segment ``basename`` matches: a literal one is statted, not listed."""
    if basename == "**":
        below = list(_below(directory, dironly))
        return ["", *below] if not directory or _isdir(directory) else below
    if has_magic(basename):
        return _matching(directory, basename, dironly)
    if not basename:
        return [basename] if os.path.isdir(directory) else []
    return [basename] if _lexists(os.path.join(directory, basename)) else []


def _matching(directory: str, pattern: str, dironly: bool) -> list[str]:
    hidden = pattern.startswith(".")
    return _names(directory, dironly, lambda name: (hidden or not name.startswith(".")) and fnmatch.fnmatch(name, pattern))


def expand(pattern: str) -> list[str]:
    """The paths ``pattern`` matches, sorted and without duplicates: what ``sorted(set(glob.glob(pattern, recursive=True)))``
    gives, with ``**`` matching zero or more directories and a wildcard leaving out a name that starts with a dot.

    Raises:
        OSError: A directory the pattern has to list cannot be listed (``filename`` names it). A directory that a
            literal segment only passes through is not listed, so it does not raise.
    """
    # The working directory itself is no match (``**/**`` joins the two empty names of its ``**`` runs); the empty
    # directory of a leading ``**/`` is only a step inside ``_expand``, kept there for ``**/x``.
    return sorted(set(_expand(pattern, False)) - {""})


def match_posix_glob(pattern: str, path: str) -> bool:
    """Match a root-relative POSIX path against a ``**``-aware glob.

    ``*`` and ``?`` stay inside one path segment; ``**/`` matches zero or more
    directories, so ``**/AGENTS.md`` also matches a root ``AGENTS.md``. A closed brace with a comma lists
    alternatives (``src/{a,b}.h``, nested ones too, an empty one included); a brace with no comma, or no closing
    ``}``, is literal. Past :data:`~dokimi.brace_alternatives.MAX_ALTERNATIVES` alternatives each outermost
    comma brace is read as ``*``, as the repository scan reads a code span. Braces nested deeper than
    :data:`~dokimi.brace_alternatives.MAX_DEPTH` are not expanded: the pattern is read with its braces literal.
    """
    return _glob_regex(pattern).fullmatch(path) is not None


@functools.lru_cache(maxsize=1024)  # mutation-ok[bump-int]: the size bounds the cache, it changes no match
def _glob_regex(pattern: str) -> re.Pattern[str]:
    alts = expand_braces(pattern)
    if not alts:  # no comma brace (nothing to star), nested past the depth cap (literal), or too many alternatives (starred)
        alts = [pattern if too_deep(pattern) else _starred(pattern)]
    return re.compile("|".join(f"(?:{_segment_regex(alt)})" for alt in alts))


def _starred(pattern: str) -> str:
    """``pattern`` with each outermost closed brace that holds a comma read as :data:`_STAR`, one segment's worth of
    any characters, never joined with a neighbouring ``*`` or brace into ``**``."""
    closed = brace_pairs(pattern)
    out, i = [], 0
    while i < len(pattern):
        if i in closed and "," in pattern[i:closed[i]]:
            out.append(_STAR)
            i = closed[i] + 1
        else:
            out.append(pattern[i])
            i += 1
    return "".join(out)


def _segment_regex(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] in ("*", _STAR):
            if not out or out[-1] != "[^/]*":  # adjacent one-segment wildcards are one: no partitions to backtrack over
                out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)
