# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claims a scan declined: text it read as a command or a path and gave no claim for, since the file is not in the tree (#2201).

``python -m tool`` is a claim only while the tree holds ``tool``, as an installed module needs none. A scan given a
baseline notes what it declined, so :func:`.lost_claims.restore_declined` can tell a file deleted under guidance that
still names it from guidance that dropped the claim. The notes are no part of the report, and a scan with no baseline keeps none."""

from __future__ import annotations

import os
import posixpath
import sys
from bisect import bisect_left
from collections.abc import Callable
from importlib.machinery import PathFinder
from typing import TYPE_CHECKING, Any

from .dependencies import noted

if TYPE_CHECKING:  # mutation-ok[negate-condition]: the import is read by type checkers only, `from __future__ import annotations` keeps the names unevaluated
    from .core import Scan

KEY = "declined"  # in the scan's cache: each note as (the claims made before it, the claim, the paths tried), absent when none are kept
DETECTED = "adapters_detected"


def keep_notes(scan: Scan, wanted: list[dict[str, Any]] | None, detected: bool) -> None:
    """Have ``scan`` note the claims it declines when the caller of the scan gave a list for them (``wanted``)."""
    if wanted is not None:
        scan.cached(KEY, list)
        scan.cached(DETECTED, lambda: detected)
        scan.bases = []  # `resolve_path` sets it only for a word it tries at a base, and :func:`action` reads it after any


def hand_over(scan: Scan, wanted: list[dict[str, Any]] | None, superseded: Callable[[dict[str, Any]], bool]) -> None:
    """Add to ``wanted`` each note as a claim of the report has it, with ``before``: how many of the scan's claims on its line come first.

    A note the repository's own claims replace (``superseded``, as for the scan's claims) is left out."""
    if wanted is None:
        return
    lines: dict[tuple[str, int], list[int]] = {}  # per line, the places in `scan.claims` of those the report keeps
    for place, c in enumerate(scan.claims):
        if not superseded(c.to_dict()):
            lines.setdefault((c.file, c.line), []).append(place)
    for made, claim, paths in scan.cached(KEY):
        note = claim.to_dict()
        if not superseded(note):
            wanted.append({**note, "source": "framework", "before": bisect_left(lines.get((claim.file, claim.line), []), made), "paths": paths})


def _divert(scan: Scan, check: Callable[[], None], paths: tuple[str, ...] = ()) -> None:
    """Run ``check`` and keep the claims it makes as notes, not as claims of the scan; a note it leaves itself takes the same place.

    ``paths`` are the files a claim ``check`` makes would be at, which tell it from another mention on its line."""
    notes, made = scan.cached(KEY), len(scan.claims)
    before = len(notes)
    check()
    inner = [(c, tried) for _, c, tried in notes[before:]]
    notes[before:] = [(made, c, tried) for c, tried in inner + [(c, paths) for c in scan.claims[made:]]]
    del scan.claims[made:]


def _explained(scan: Scan, bases: list[str], paths: list[str], target: str, why: str) -> tuple[str, str]:
    """``unresolved`` and ``why`` of a note's missing ``target``, one of ``paths`` tried from ``bases``, with the ``.gitignore`` rule, build rule or declared dependency that explains it.

    Never ``fail``, also after a ``cd``: :meth:`.Scan.add` names a declared dependency only for an ``unresolved`` claim."""
    scan.bases = bases  # a build rule is read below each of them; only `resolve_path` sets them otherwise, and it may not have run
    return noted(scan, target, paths, why, scan._missing(paths, target.endswith("/"), why, "unresolved"))


def _decline(scan: Scan, claim: tuple[str, int, str, str], bases: list[str], paths: list[str], target: str, why: str, text: str) -> None:
    """Note ``claim`` (file, line, kind, text), whose file would be one of ``paths``, with what :func:`_explained` finds for it."""
    if scan.cached(KEY) is None:
        return
    status, why = _explained(scan, bases, paths, target, why)
    _divert(scan, lambda: scan.add(*claim, status, why, text), tuple(paths))


def cmake_miss(scan: Scan, bases: list[str], dirs: list[str], src: str, status: str, why: str) -> tuple[str, str]:
    """The verdict of ``-S src``, whose ``CMakeLists.txt`` none of ``dirs`` holds. With the adapter off it is a note, explained as the others are."""
    if "cmake" in scan.adapters:
        return status, why
    paths = [posixpath.normpath(posixpath.join(d, "CMakeLists.txt")) for d in dirs]
    return _explained(scan, bases, paths, posixpath.normpath(posixpath.join(src, "CMakeLists.txt")), why)


def pytest_module(scan: Scan, bases: list[str], name: str, verdict: tuple[str, str]) -> tuple[str, str]:
    """``verdict`` of the module ``--pyargs name``. A miss noted for an adapter that is off is explained from where a literal ``cd`` moved, else ``bases``, and their ``src/``."""
    # mutation-ok[drop-clause]: `lost_claims._lost` leaves out an `ok` note and an explained one alike
    if "pytest" in scan.adapters or verdict[0] == "ok":
        return verdict
    if cd := scan.cd_dirs:  # empty after a `cd` the scan cannot follow: `bases` stay
        bases = cd  # as for `python -m`: a rule for another directory's file explains nothing
    roots, rel = [r for b in bases for r in (b, posixpath.join(b, "src"))], name.replace(".", "/")
    paths = [posixpath.normpath(posixpath.join(r, rel + end)) for r in roots for end in (".py", "/__init__.py")]
    return _explained(scan, roots, paths, rel, verdict[1])


def module(scan: Scan, file: str, line: int, name: str, text: str, roots: list[str]) -> None:
    """``python -m name`` whose first part no import root of ``roots`` holds.

    A module the standard library runs needs no file of the tree, so its note is ``ok`` and never comes back; it holds its place."""
    if scan.cached(KEY) is None:
        return
    top, rel = name.split(".")[0], name.replace(".", "/")
    claim = (file, line, "script_path", name)
    if _stdlib_runs(name):
        _divert(scan, lambda: scan.add(*claim, "ok", "a module of the standard library", text))
    else:
        paths = [posixpath.normpath(posixpath.join(r, rel + end)) for r in roots for end in (".py", "/__main__.py")]
        _decline(scan, claim, roots, paths, rel, f"no import root holds {top} now", text)


def _stdlib_runs(name: str) -> bool:
    """Whether ``python -m name`` finds a module, or a package with a ``__main__``, in the standard library of this Python. Nothing is imported."""
    parts = name.split(".")
    if parts[0] not in sys.stdlib_module_names:
        return False  # mutation-ok[return-none]: the only caller reads the result as a condition
    where = [os.path.dirname(os.__file__)]
    for part in parts:
        spec = PathFinder.find_spec(part, where)
        if spec is None:
            return False  # mutation-ok[return-none]: the only caller reads the result as a condition
        where = list(spec.submodule_search_locations or ())
    return not where or PathFinder.find_spec("__main__", where) is not None


def action(scan: Scan, file: str, line: int, kind: str, word: str, text: str) -> None:
    """A path ``resolve_path`` reads as no path: ``owner/name@ref`` is a GitHub Action unless a file has that name."""
    name = word.strip().rstrip(".,:;")
    if scan.cached(KEY) is not None and "/" in name.partition("@")[0] and "@" in name:
        paths = [posixpath.normpath(posixpath.join(b, name)) for b in scan.bases]
        _decline(scan, (file, line, kind, word), scan.bases, paths, name, "it reads as a GitHub Action now", text)


def suffix_pair(scan: Scan, file: str, line: int, span: str, text: str, bases: list[str]) -> None:
    """``lib32/64``, read as the names ``lib32`` and ``lib64`` when no directory ``lib32`` is at one of ``bases``."""
    paths = [posixpath.normpath(posixpath.join(b, span)) for b in bases]
    _decline(scan, (file, line, "path", span), bases, paths, span, "it reads as two names now", text)


def pytest_word(scan: Scan, file: str, line: int, path: str, verdict: tuple[str, str] | None, module_name: bool, text: str) -> None:
    """A pytest argument that gives no ``pytest_path`` claim: an Action's shape, or a name of ``--pyargs`` (``module_name``) no path resolves, which is a ``pytest_module`` claim then."""
    if verdict is None:
        action(scan, file, line, "pytest_path", path, text)
    elif module_name and not verdict[0].startswith("ok"):
        paths = [posixpath.normpath(posixpath.join(b, path)) for b in scan.bases]
        _decline(scan, (file, line, "pytest_path", path), scan.bases, paths, path, "pytest reads it as a module name now", text)


def by_adapter(scan: Scan, check: Callable[[], None]) -> None:
    """Note what ``check``, the check of an adapter that is off, would claim: a detected adapter is off since its last file left the tree. One the manifest's ``build_systems`` leaves out is not asked."""
    if scan.cached(DETECTED):
        _divert(scan, check)
