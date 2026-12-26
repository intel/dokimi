# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where a bare file name in guidance is read: in the directory a parent list item names, or in ``.github/workflows/``.

A bare name is otherwise ``ok_basename`` when some file has it. A scan alone cannot see a rename or a move and never
fails it; with ``--baseline`` a name whose file is renamed or deleted, or whose matched file of several is deleted, is
``fail_regressed``, while a name with one match whose file moves under the same name stays ``ok_basename``
(docs/repo-evaluation-contract.md, section 8).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from .workflows import WORKFLOWS

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces

_DIR_SPAN = re.compile(r"/?[\w@+.][\w@+./-]*")  # a code span read as the name of a directory: no space, glob or placeholder


def under_verdict(scan: Scan, under: str | None, name: str) -> tuple[str, str] | None:
    """``ok`` or ``fail`` for a bare ``name`` read in the directory ``under`` that a parent list item names, else ``None``.

    A glob of ``*`` is read as ``<under>/<name>`` (:func:`_glob_verdict`); a name with a ``?``, ``[``, ``<placeholder>`` or ``{brace}`` keeps its reading."""
    if not under or "/" in name or any(c in name for c in "?[<>{"):
        return None
    path = posixpath.join(under, name)
    if sub := scan.submodule_of([path]):
        return "unresolved", f"inside the submodule {sub}, which this snapshot does not hold"
    if "*" in name:
        return _glob_verdict(scan, under, name, path)
    if scan.exists(path):
        scan.matched = path
        return "ok", path
    if _suffix(scan, name):
        return None
    why = f"{under}/ exists but {path} does not; a bare name in a list item under one that names {under}/ is read there"
    return scan._missing(_probes(scan, under, name), False, why, "fail")


def _glob_verdict(scan: Scan, under: str, pat: str, path: str) -> tuple[str, str]:
    """``ok`` naming a match of the glob ``path`` (``pat`` in ``under``, or in the directory a link ``under`` names), else ``fail``
    unless a ``.gitignore`` or build rule explains the miss or it names a changelog fragment. ``scan.matched`` stays empty and ``scan.glob_files`` holds the matches: any of them satisfies it."""
    real = scan._dir_of(under) or under  # mutation-ok[drop-clause]: `under` is a directory list_dirs found with `_is_dir`, so `_dir_of` gives no None
    if hits := scan._glob_hits(pat, real):
        scan.glob_files = [posixpath.join(under, posixpath.relpath(h, real)) for h in hits]
        return "ok", f"glob {path} -> e.g. {scan.glob_files[0]}"
    why = f"{under}/ exists but nothing in it matches {pat}; a bare glob in a list item under one that names {under}/ is read there"
    probes = [posixpath.normpath(posixpath.join(d, n)) for d in (under, real) for n in scan._probes(pat)]  # only the name is filled
    return scan._missing(list(dict.fromkeys(probes)), False, why, "fail", written=[path, posixpath.join(real, pat)])


def _suffix(scan: Scan, name: str) -> bool:
    """Whether ``name`` (``.lock.yml``, ``.d.ts``) is the end of a longer file name of the tree: a suffix, not a missing file."""
    return name.startswith(".") and any(f.endswith(name) and posixpath.basename(f) != name for f in scan.files)


def _probes(scan: Scan, directory: str, name: str) -> list[str]:
    """``name`` in ``directory`` as written and in the directory of the tree it links to, where a ``.gitignore`` may name it."""
    real = scan._dir_of(directory) or directory
    return [posixpath.join(directory, name), posixpath.normpath(posixpath.join(real, name))]


def bare(scan: Scan, file: str, name: str, is_dir: bool, cands: list[str], tried: str, written_bare: bool,
         near: tuple[str, ...] = ()) -> tuple[str, str]:
    """The verdict of a bare ``name`` that is at none of ``cands``: see :func:`workflow_verdict` (only when ``written_bare``: the
    claim had no ``/`` before it was normalised), else ``ok_basename`` when some file or directory has the name, else ``unresolved`` (:meth:`Scan._unplaced` notes a declared dependency).

    The reason names the match nearest the claim (:func:`nearest`; ``near`` are the directories the claim's list item names) and ``scan.matched`` holds it."""
    if written_bare and (flow := workflow_verdict(scan, file, name, is_dir)):
        return flow
    hits = nearest(scan, scan._named(name, is_dir), file, near)
    if any(not scan.submodule_of([h]) for h in hits):
        scan.matched = hits[0]
        return "ok_basename", f"bare name; {len(hits)} match(es), e.g. {hits[0]}"
    return scan._unplaced(name, cands, is_dir, tried)


def nearest(scan: Scan, hits: list[str], file: str, near: tuple[str, ...]) -> list[str]:
    """``hits`` by nearness to a claim in ``file`` (:func:`_nearness`); the path order of ``hits`` breaks a tie."""
    return sorted(hits, key=_nearness(scan, file, near))


def as_near(scan: Scan, hits: list[str], file: str, near: tuple[str, ...]) -> list[str]:
    """Those of ``hits``, as :func:`nearest` orders them, that are as near as the first."""
    key = _nearness(scan, file, near)
    return [h for h in hits if key(h) == key(hits[0])]


def _nearness(scan: Scan, file: str, near: tuple[str, ...]) -> Callable[[str], tuple[bool, bool, int]]:
    """The sort key of a match of a claim in ``file``: outside a submodule, under a directory of ``near``, then the most leading
    directories shared with ``file`` (a match under its own directory shares all of them)."""
    parts = posixpath.dirname(file).split("/") if "/" in file else []

    def key(hit: str) -> tuple[bool, bool, int]:
        shared = 0  # mutation-ok[bump-int]: the start is the same for every hit, so the order is the same
        for a, b in zip(parts, hit.split("/")[:-1], strict=False):  # mutation-ok[bump-int]: the last directory of a hit matters only when the hit sits in an ancestor of the file, which the caller resolves before any bare name
            if a != b:
                break
            shared += 1  # mutation-ok[bump-int]: another step scales every count alike, so the order is the same
        return bool(scan.submodule_of([hit])), not any(hit.startswith(d + "/") for d in near), -shared

    return key


def item_dirs(scan: Scan, pieces: Pieces, bases: list[str]) -> dict[int, tuple[str, ...]]:
    """For each code span of a list item with another one, the directories its other spans name (see :func:`_span_dir`), keyed
    by the index of the span in ``pieces.spans``. A span of a paragraph has none."""
    members: dict[int, list[int]] = {}
    for i, (n, _, _) in enumerate(pieces.spans):
        item = pieces.item_of.get(n, n if n in pieces.items else None)
        if item is not None:
            members.setdefault(item, []).append(i)
    found: dict[int, tuple[str, ...]] = {}
    for idx in members.values():
        dirs = {i: _span_dir(scan, pieces.spans[i][1], bases) for i in idx}
        for i in idx:
            if named := tuple(dict.fromkeys(d for j, d in dirs.items() if j != i and d)):
                found[i] = named
    return found


def workflow_verdict(scan: Scan, file: str, name: str, is_dir: bool) -> tuple[str, str] | None:
    """For a ``.yml`` or ``.yaml`` ``name`` in a guidance file under ``.github/``: ``ok`` when ``.github/workflows/`` has it,
    ``fail`` when no file anywhere has it and that directory exists, else ``None``."""
    if is_dir or not file.startswith(".github/") or not name.endswith((".yml", ".yaml")) or not scan._is_dir(WORKFLOWS.rstrip("/")):
        return None
    path = WORKFLOWS + name
    if sub := scan.submodule_of([path]):
        return "unresolved", f"inside the submodule {sub}, which this snapshot does not hold"
    if scan.exists(path):
        scan.matched = path
        return "ok", path
    if scan._named(name, False) or _suffix(scan, name):
        return None
    why = f"{WORKFLOWS} exists but {path} does not, and no file is named {name}; a bare .yml name in guidance under .github/ is read in {WORKFLOWS}"
    return scan._missing(_probes(scan, WORKFLOWS.rstrip("/"), name), False, why, "fail")


def list_dirs(scan: Scan, pieces: Pieces, bases: list[str]) -> dict[int, str]:
    """For the first code span of a list item nested under one with a code span that names a directory, that directory, keyed by the index of the span in ``pieces.spans``.

    The nearest item above that has a code span decides: its one directory (a span of a directory of the tree, with or
    without a trailing ``/``), none when it names no directory or two. The spans of an item are those of its first line and
    of the lines that continue it; only the first of them is the name the item lists, a later one is read as outside a list.
    A bold name at the head of the item (``pieces.strong``) is one such name, and the first code span is another, also when
    it is a repeat of the bold name left out of ``spans`` (``pieces.dropped``): the span after it is then not the first.
    """
    spans: dict[int, list[str]] = {}
    for n, span, _ in pieces.spans:
        spans.setdefault(pieces.item_of.get(n, n), []).append(span)
    found: dict[int, str] = {}
    seen: set[tuple[int, bool]] = set()
    for pos, n in pieces.dropped:  # a code span that repeated the bold name was the first one: no later span is
        item = pieces.item_of.get(n, n)
        if not any(pieces.item_of.get(m, m) == item and j not in pieces.strong for j, (m, _, _) in enumerate(pieces.spans[:pos])):
            seen.add((item, False))
    for i, (n, _, _) in enumerate(pieces.spans):
        item = pieces.item_of.get(n, n)
        if (item, i in pieces.strong) in seen:  # the bold name at the head and the first code span each get the directory
            continue
        seen.add((item, i in pieces.strong))
        for parent in pieces.parents.get(n, []):
            if parent in spans:
                dirs = {d for s in spans[parent] if (d := _span_dir(scan, s, bases))}
                if len(dirs) == 1:
                    found[i] = dirs.pop()
                break
    return found


def _span_dir(scan: Scan, span: str, bases: list[str]) -> str | None:
    """The directory a code span names, tried at the root or at each of ``bases``, else ``None``."""
    rel = posixpath.normpath(span.strip("/")) if _DIR_SPAN.fullmatch(span) else "."
    if rel == "." or rel.startswith(".."):
        return None
    return next((d for b in ([""] if span.startswith("/") else bases) if scan._is_dir(d := posixpath.normpath(posixpath.join(b, rel)))), None)
