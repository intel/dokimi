# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What ``runs rm`` and ``runs gc`` remove from the runs root (#94 §2.3, R3).

A run is the artifacts that carry one ``run_id``, as ``runs list`` groups them: a file that is not
an artifact, or an artifact with no ``run_id``, belongs to no run, and only ``runs rm PATH``
removes it. Directories stay, bar those below. A run with a directory of its own (#94 R2, a
``run.json`` among its artifacts) also takes the report beside each of its artifacts there (not
beside its own records) and the subdirectories it leaves empty, so the directory's name is free
again. Nothing here prints or exits.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Mapping

from dokimi.artifacts import is_run_id
from dokimi.runs.scan import (
    BASELINE_POINTERS,
    Artifact,
    Unreadable,
    by_run,
    identity,
    lookup,
    plain,
    read_error_reason,
    scan,
    timestamp,
)
from dokimi.runs.rundir import RUN_FILE
from dokimi.runs.show import contained, find_run, listed_inputs
from dokimi.files import InputError

_AGE = re.compile(r"(\d{1,5})d")
#: The run directory's own records: no command writes a report beside them, so a ``run.md`` there is the user's.
_NO_REPORT = ("run", "plan", "result")
#: The subdirectories a run makes in its directory before it saves a file there (matrix-run's ``cells/``).
_RUN_SUBDIRS = ("cells",)


@dataclass
class Removal:
    """What a removal takes away (or, before :func:`apply`, would): the artifacts of whole runs,
    newest first, or one file (``file``); paths are relative to ``root``."""

    root: Path
    runs: list[list[Artifact]] = field(default_factory=list)
    file: Path | None = None
    file_bytes: int = 0
    kept: dict[str, str] = field(default_factory=dict)  # run_id -> the baseline that holds it
    unreadable: list[Unreadable] = field(default_factory=list)  # left in place
    not_removed: list[Unreadable] = field(default_factory=list)  # filled by apply
    changed: list[Path] = field(default_factory=list)  # filled by apply: replaced, so kept
    file_identity: tuple[int, int, int, int] | None = None
    reports: dict[Path, int] = field(default_factory=dict)  # a run directory's reports -> their size

    @property
    def paths(self) -> list[Path]:
        return [a.path for run in self.runs for a in run] + list(self.reports) + ([self.file] if self.file else [])

    @property
    def size_bytes(self) -> int:
        return sum(a.size_bytes for run in self.runs for a in run) + sum(self.reports.values()) + self.file_bytes


def parse_age(text: str) -> timedelta:
    """``30d`` as 30 days (#94 §2.3 spells the age so). Raises ``ValueError`` for anything else."""
    match = _AGE.fullmatch(text)
    if not match:
        raise ValueError(f"{text!r} is not an age in days, such as 30d")
    return timedelta(days=int(match.group(1)))


def _one_file(root: Path, address: str) -> Removal:
    """The file ``address`` names under ``root``, as ``runs show`` reads a path; a symlink is
    itself the file (its target is never removed). Raises ``InputError`` for anything else."""
    _, entry, found = contained(root, address, follow_last=False)
    if stat.S_ISDIR(found.st_mode):
        raise InputError(f"{plain(address)} is a directory; runs rm takes a run_id or one file")
    file = Path(os.path.relpath(entry, os.path.realpath(root)))
    if file.parts[0] == BASELINE_POINTERS or _in_store(root, entry):  # it would bypass the lock
        raise InputError(f"{plain(address)} is in the baselines' store {BASELINE_POINTERS}/; "
                         "runs baseline rm NAME removes a baseline")
    return Removal(root=root, file=file, file_bytes=found.st_size, file_identity=identity(found))


def _in_store(root: Path, entry: str) -> bool:
    """Whether ``entry`` lies in the baselines' store by identity: a symlinked ``.baselines``, or one
    spelled in another case on a case-insensitive file system, resolves under another name."""
    try:
        return os.path.samestat(os.stat(os.path.dirname(entry)), os.stat(root / BASELINE_POINTERS))
    except OSError:  # no store, or no directory to compare: nothing to bypass
        return False


def plan_rm(root: Path, address: str) -> Removal:
    """The artifacts of the run ``address`` names, read as ``runs show`` reads it; or the one file.

    Raises ``InputError`` as :func:`dokimi.runs.show.find_run` does, and for a path that is not a
    file under the root.
    """
    run = find_run(root, address)
    if run is None:
        return _one_file(root, address)
    return _with_reports(Removal(root=root, runs=[run.artifacts], unreadable=run.unreadable))


def _homes(run: list[Artifact]) -> set[Path]:
    """The run's own directories: those holding a ``run.json`` among its artifacts."""
    return {a.path.parent for a in run if a.path.name == RUN_FILE and a.kind == "run"}


def _with_reports(removal: Removal) -> Removal:
    """``removal`` with the report (``<stem>.md``, a regular file) beside each artifact of a run in that
    run's own directory: the run wrote it there (docs/run-directories.md), and nothing else names it."""
    for run in removal.runs:
        homes = _homes(run)
        for artifact in run:
            report = artifact.path.with_suffix(".md")
            if artifact.kind in _NO_REPORT or not homes.intersection(report.parents):
                continue
            found = lookup(removal.root / report, follow_symlinks=False)
            if found is not None and stat.S_ISREG(found.st_mode):
                removal.reports[report] = found.st_size
    return removal


def baseline_runs(entries: list[dict]) -> dict[str, str]:
    """The ``run_id`` each saved baseline copy carries -> the baseline's name; a copy saved before
    the envelope carries none. Raises ``InputError`` when a copy cannot be read or is not a JSON
    object, since the run it holds is then not known."""
    held: dict[str, str] = {}
    for entry in entries:
        try:
            found = lookup(entry["path"])
            if found is not None and not stat.S_ISREG(found.st_mode):  # a FIFO would block gc
                raise OSError(errno.EINVAL, "not a regular file")
            data = json.loads(Path(entry["path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise InputError(f"baseline {plain(entry['name'])}: {plain(entry['path'])}: "
                             f"{read_error_reason(exc)}, so the run it holds is not known") from exc
        if not isinstance(data, dict):  # #1332: an array or scalar names no run
            raise InputError(f"baseline {plain(entry['name'])}: {plain(entry['path'])}: not a JSON "
                             "object, so the run it holds is not known")
        run_id = data.get("run_id")
        if isinstance(run_id, str) and is_run_id(run_id):
            held.setdefault(run_id, entry["name"])
    return held


def plan_gc(root: Path, cutoff: float, held: Mapping[str, str]) -> Removal:
    """The runs under ``root`` whose newest artifact is older than ``cutoff`` (POSIX seconds),
    bar those in ``held`` (run_id -> baseline name), which are named in ``kept``.

    Raises ``InputError`` when an entry under the root cannot be read: it may be a newer artifact
    of a run that would otherwise go, so nothing is selected (docs/runs.md).
    """
    result = scan(root)
    if result.unreadable:
        first, n = result.unreadable[0], len(result.unreadable)
        raise InputError(f"{n} {'entry' if n == 1 else 'entries'} under the runs root "
                         f"{plain(root.as_posix())}/ could not be read (first: "
                         f"{plain(first.path.as_posix())}: {plain(first.reason)}); one may belong "
                         "to a run gc would remove, so it removes nothing")
    removal = Removal(root=root)
    for run in by_run(result.artifacts):
        run_id = run[0].run_id
        if run_id is None or max(timestamp(a) for a in run) >= cutoff:
            continue
        if run_id in held:
            removal.kept[run_id] = held[run_id]
        else:
            removal.runs.append(run + listed_inputs(root, run, result.artifacts))
    return _with_reports(removal)


def _replaced(removal: Removal, path: Path, read: Mapping[Path, tuple | None]) -> bool:
    """Whether ``path`` holds something other than what was selected (a save since, say): an
    artifact as the scan read it (links followed), the one file as it was looked up (not)."""
    if path == removal.file:
        expected, found = removal.file_identity, lookup(removal.root / path, follow_symlinks=False)
    else:
        expected, found = read.get(path), lookup(removal.root / path)  # a report: not read, so not checked
    return found is not None and expected is not None and identity(found) != expected


def apply(removal: Removal) -> None:
    """Remove every path of ``removal`` that still holds what was selected; one replaced since
    goes to ``changed`` and stays, one that cannot be removed to ``not_removed``, so ``paths``
    and ``size_bytes`` are then what was removed. A path already gone counts as removed."""
    read = {a.path: a.identity for run in removal.runs for a in run}
    for path in removal.paths:
        try:
            if _replaced(removal, path, read):
                removal.changed.append(path)
                continue
            (removal.root / path).unlink(missing_ok=True)
        except OSError as exc:
            removal.not_removed.append(Unreadable(path, f"cannot remove: {exc.strerror or exc}"))
    left = {u.path for u in removal.not_removed} | set(removal.changed)
    _prune(removal)
    removal.reports = {path: size for path, size in removal.reports.items() if path not in left}
    removal.runs = [kept for run in removal.runs if (kept := [a for a in run if a.path not in left])]
    if removal.file in left:
        removal.file, removal.file_bytes = None, 0


def _prune(removal: Removal) -> None:
    """Remove the subdirectories of a run's own directory (``cells/``) that its removal left empty; the
    directory itself stays (docs/run-directories.md: an emptied one can be used again)."""
    for run in removal.runs:
        homes = _homes(run)
        below = {parent for a in run for parent in a.path.parents
                 if any(home in parent.parents for home in homes)}
        below |= {home / name for home in homes for name in _RUN_SUBDIRS}  # also one no file was saved in
        for directory in sorted(below, key=lambda p: len(p.parts), reverse=True):
            try:
                (removal.root / directory).rmdir()
            except OSError:  # not empty (a file of the user's), or already gone
                pass
