# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""From a run to the artifact a command reads: ``--eval RUN`` for ``--eval FILE`` (#94 §2.3, R2).

A command that reads an earlier result takes the file, as before, or the run that wrote it: a
run's directory, or the ``run_id`` or name of a run directory under the runs root. The run's
``run.json`` (``run.v1``) lists its artifacts by kind, and :func:`resolve` picks the one of the
kind the command reads. Rules and errors: ``docs/runs.md``.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.artifacts import is_run_id, schema_errors
from dokimi.runs.rundir import RUN_FILE
from dokimi.runs.scan import (
    Unreadable,
    existing_root,
    load_document,
    lookup,
    plain,
    read_error_reason,
    scan,
    select,
)
from dokimi.utils import InputError


@dataclass(frozen=True)
class _Run:
    """A run directory and its ``run.json``."""

    path: Path
    record: dict[str, Any]


def resolve(ref: str, kind: str, *, flag: str) -> str:
    """The path a command reads for ``ref``: :func:`resolve_with` without a second kind."""
    return resolve_with(ref, kind, flag=flag)[0]


def resolve_with(ref: str, kind: str, *, flag: str, beside: str | None = None) -> tuple[str, str | None]:
    """The path a command reads for ``ref``, given to ``flag``: its ``kind`` artifact when ``ref``
    names a run, else ``ref`` itself.

    A file at ``ref`` wins, so a path reads as before; so does a missing path that cannot be a
    run id (``eval/x.json``), for the reader's own error. A directory holding a ``run.json`` is
    that run. Any other ``ref`` with a run id's characters, a directory without ``run.json``
    too (the ``eval/`` writers make), names the run under the runs root whose ``run.json`` has
    it as ``run_id`` or ``name``; when no run has it, such a directory is returned as ``ref``.

    The second path is the run's ``beside`` artifact (the answers an eval judged), ``None`` when
    ``ref`` names no run, or the run lists none, more than one, or one whose file is not there: it
    never refuses the ``kind`` read, as the reader has no flag to pick one by. A reader that looks for it next to the file
    (``eval/`` and ``answers/``) cannot find it in a run directory.

    Raises:
        InputError: no run has that ``run_id`` or name (or there is no runs root, or it cannot be
            listed), or two have;
            the run has not ended ``complete`` (its artifacts may cover part of it: their path
            still reads them); its ``run.json`` is not a regular file, cannot be read or does
            not meet ``run.v1``; it
            lists no ``kind`` artifact, more than one, or one whose file is not there.
    """
    run = _run_of(ref, flag)
    if run is None:
        return ref, None
    named = f"{flag} {plain(ref)}"
    path = str(_artifact(run, kind, named))
    return path, _beside(run, beside) if beside is not None else None


def _beside(run: _Run, kind: str) -> str | None:
    """The one ``kind`` file ``run`` lists, ``None`` when it lists none, more, or one that is not a file."""
    listed = [a["path"] for a in run.record["artifacts"] if a["kind"] == kind]
    if len(listed) != 1:
        return None
    found = _stat(str(run.path / listed[0]))
    return str(run.path / listed[0]) if found is not None and stat.S_ISREG(found.st_mode) else None


def _run_of(ref: str, flag: str) -> _Run | None:
    """The run ``ref`` names, ``None`` when it is a file or names none (see :func:`resolve_with`)."""
    found = _stat(ref)
    if found is not None and not stat.S_ISDIR(found.st_mode):
        return None
    named = f"{flag} {plain(ref)}"
    record = _stat(os.path.join(ref, RUN_FILE)) if found is not None else None
    if record is not None:
        if not stat.S_ISREG(record.st_mode):  # opening a FIFO would block, as runs.scan says
            raise InputError(f"{named}: {plain(os.path.join(ref, RUN_FILE))} is not a regular file")
        return _read_run(Path(ref) / RUN_FILE, named)
    if is_run_id(ref):
        return _find_run(ref, named, is_dir=found is not None)
    return None


def _stat(path: str) -> os.stat_result | None:
    """What :func:`~dokimi.runs.scan.lookup` finds at ``path``; ``None`` also when it cannot look."""
    try:
        return lookup(path)
    except (OSError, ValueError):  # no permission, a NUL in the path: the reader reports it
        return None


def _read_run(path: Path, named: str) -> _Run:
    """The run whose ``run.json`` is at ``path``, checked against ``run.v1``."""
    try:
        record = load_document(path, "run.v1")
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"{named}: {plain(str(path))}: {read_error_reason(exc)}") from exc
    return _checked(path, record, named)


def _checked(path: Path, record: dict[str, Any], named: str) -> _Run:
    errors = schema_errors("run.v1", record)
    if errors:
        raise InputError(f"{named}: {plain(str(path))} does not meet run.v1: {plain(errors[0])}")
    return _Run(path.parent, record)


def _find_run(ref: str, named: str, *, is_dir: bool) -> _Run | None:
    """The run under the runs root whose ``run_id`` or ``name`` is ``ref``; ``None`` when none is
    and ``ref`` is a directory."""
    try:
        root = existing_root().path
    except InputError as exc:
        if is_dir:
            return None
        raise InputError(f"{named}: no file of that name, and {exc}") from exc
    result = scan(root)
    matches = []
    for artifact in select(result.artifacts, ["run"]):
        if artifact.path.name != RUN_FILE:  # a copy (previous-run.json) is no second run
            continue
        path = root / artifact.path
        try:
            record = load_document(path, "run.v1")
        except (OSError, ValueError, RecursionError) as exc:  # changed since the scan
            result.unreadable.append(Unreadable(artifact.path, read_error_reason(exc), "run.v1"))
            continue
        if ref in (record.get("run_id"), record.get("name")):
            matches.append((path, record))
    if len(matches) > 1:
        listed = ", ".join(plain(str(path.parent)) for path, _ in matches)
        raise InputError(f"{named}: {len(matches)} runs under {plain(str(root))}/ have that run_id "
                         f"or name ({listed}): give the directory of one")
    if matches:
        return _checked(*matches[0], named)
    if is_dir:
        return None
    raise _no_run(root, result.unreadable, named)


def _no_run(root: Path, unreadable: list[Unreadable], named: str) -> InputError:
    """The error for a name no run under ``root`` has, with what the scan could not read."""
    unlisted = next((u for u in unreadable if u.path == Path(".")), None)
    if unlisted:  # the scan saw nothing at all, as runs show RUN_ID says
        return InputError(f"{named}: no file of that name, and the runs root {plain(str(root))}/ cannot "
                          f"be listed, so no run can be looked up ({plain(unlisted.reason)})")
    where = f"no file of that name, and no run under {plain(str(root))}/ has it as its run_id or name"
    if unreadable:
        first = unreadable[0]
        where += (f" ({len(unreadable)} entries could not be read, the first "
                  f"{plain(first.path.as_posix())}: {plain(first.reason)})")
    return InputError(f"{named}: {where}")


def _artifact(run: _Run, kind: str, named: str) -> Path:
    """The one ``kind`` artifact a complete ``run`` lists; it must be a file."""
    record = run.record
    listed = [a["path"] for a in record["artifacts"] if a["kind"] == kind]
    where = plain(str(run.path))
    if record["status"] != "complete":
        stop = f", {record['stop']['reason']}" if record["stop"] else ""
        files = f" ({plain(', '.join(str(run.path / p) for p in listed))})" if listed else ""
        raise InputError(f"{named}: run {where} is not complete ({record['status']}{stop}), so its "
                         f"{kind} may cover only part of it: give the file's path{files} to read it anyway")
    if not listed:
        kinds = ", ".join(sorted({a["kind"] for a in record["artifacts"]})) or "none"
        raise InputError(f"{named}: run {where} has no {kind} artifact (it lists: {kinds})")
    if len(listed) > 1:
        raise InputError(f"{named}: run {where} has {len(listed)} {kind} artifacts "
                         f"({plain(', '.join(listed))}): give the path of one")
    path = run.path / listed[0]
    found = _stat(str(path))
    if found is None or not stat.S_ISREG(found.st_mode):
        raise InputError(f"{named}: run {where} lists its {kind} as {plain(listed[0])}, "
                         "which is not a file there")
    return path
