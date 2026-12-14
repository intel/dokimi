# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where a bare file name in guidance is read: in the directory a parent list item names, or in ``.github/workflows/``.

A bare name is otherwise ``ok_basename`` when some file has it, which cannot see a rename or a move, and never ``fail``
(docs/repo-evaluation-contract.md, section 8).
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from .workflows import WORKFLOWS

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces

_DIR_SPAN = re.compile(r"/?[\w@+.][\w@+./-]*")  # a code span read as the name of a directory: no space, glob or placeholder


def under_verdict(scan: Scan, under: str | None, name: str) -> tuple[str, str] | None:
    """``ok`` or ``fail`` for a bare ``name`` read in the directory ``under`` that a parent list item names, else ``None``."""
    if not under or "/" in name or any(c in name for c in "*<>{?["):
        return None
    path = posixpath.join(under, name)
    if sub := scan.submodule_of([path]):
        return "unresolved", f"inside the submodule {sub}, which this snapshot does not hold"
    if scan.exists(path):
        return "ok", path
    if _suffix(scan, name):
        return None
    why = f"{under}/ exists but {path} does not; a bare name in a list item under one that names {under}/ is read there"
    return scan._missing(_probes(scan, under, name), False, why, "fail")


def _suffix(scan: Scan, name: str) -> bool:
    """Whether ``name`` (``.lock.yml``, ``.d.ts``) is the end of a longer file name of the tree: a suffix, not a missing file."""
    return name.startswith(".") and any(f.endswith(name) and posixpath.basename(f) != name for f in scan.files)


def _probes(scan: Scan, directory: str, name: str) -> list[str]:
    """``name`` in ``directory`` as written and in the directory of the tree it links to, where a ``.gitignore`` may name it."""
    real = scan._dir_of(directory) or directory
    return [posixpath.join(directory, name), posixpath.normpath(posixpath.join(real, name))]


def bare(scan: Scan, file: str, name: str, is_dir: bool, cands: list[str], tried: str, written_bare: bool) -> tuple[str, str]:
    """The verdict of a bare ``name`` that is at none of ``cands``: see :func:`workflow_verdict` (only when ``written_bare``: the
    claim had no ``/`` before it was normalised), else ``ok_basename`` when some file or directory has the name, else ``unresolved`` (:meth:`Scan._unplaced` notes a declared dependency)."""
    if written_bare and (flow := workflow_verdict(scan, file, name, is_dir)):
        return flow
    hits = scan._named(name, is_dir)
    if any(not scan.submodule_of([h]) for h in hits):
        return "ok_basename", f"bare name; {len(hits)} match(es), e.g. {hits[0]}"
    return scan._unplaced(name, cands, is_dir, tried)


def workflow_verdict(scan: Scan, file: str, name: str, is_dir: bool) -> tuple[str, str] | None:
    """For a ``.yml`` or ``.yaml`` ``name`` in a guidance file under ``.github/``: ``ok`` when ``.github/workflows/`` has it,
    ``fail`` when no file anywhere has it and that directory exists, else ``None``."""
    if is_dir or not file.startswith(".github/") or not name.endswith((".yml", ".yaml")) or not scan._is_dir(WORKFLOWS.rstrip("/")):
        return None
    path = WORKFLOWS + name
    if sub := scan.submodule_of([path]):
        return "unresolved", f"inside the submodule {sub}, which this snapshot does not hold"
    if scan.exists(path):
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
    """
    spans: dict[int, list[str]] = {}
    for n, span, _ in pieces.spans:
        spans.setdefault(pieces.item_of.get(n, n), []).append(span)
    found: dict[int, str] = {}
    seen: set[int] = set()
    for i, (n, _, _) in enumerate(pieces.spans):
        item = pieces.item_of.get(n, n)
        if item in seen:
            continue
        seen.add(item)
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
