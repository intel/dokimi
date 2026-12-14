# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One artifact under the runs root: its kind, whether it meets its schema, what it holds and
what lies next to it; or one run, the artifacts that share a ``run_id`` (with the input-kind files its
``run.json`` lists, which carry none). A failed schema is reported, not raised: showing is not a gate."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from dokimi.artifacts import INPUT_KINDS, is_run_id, schema_errors, schema_version_for, summary_errors
from dokimi.runs.kinds import VERSION_KINDS, contents
from dokimi.runs.scan import (
    Artifact,
    Unreadable,
    head_version,
    inside,
    load_document,
    lookup,
    plain,
    read_artifact,
    read_error_reason,
    scan,
)
from dokimi.files import InputError

#: Entries of the artifact's directory that ``runs show`` names; the rest are only counted.
MAX_SIBLINGS = 20


@dataclass(frozen=True)
class Sibling:
    """An entry beside the artifact: a file (with its schema_version, if it opens with one)
    or a directory (``name`` ends in ``/``)."""

    name: str
    schema_version: str | None = None


@dataclass
class Shown:
    """What ``runs show`` prints about one artifact."""

    artifact: Artifact
    schema: str  # the schema version the document was checked against
    errors: list[str]
    contents: dict[str, int]
    siblings: list[Sibling] = field(default_factory=list)
    siblings_total: int = 0
    siblings_error: str | None = None


def pick(root: Path, address: str, follow_symlinks: bool = True) -> Path:
    """The path ``address`` is read as: the first of ``root/address`` and ``address`` (from the
    working directory) that exists, else ``root/address``; with ``follow_symlinks`` False a
    symlink exists whatever its target. Raises ``OSError`` as :func:`lookup`.
    """
    candidates = [root / address, Path(address)]
    return next((p for p in candidates if lookup(p, follow_symlinks)), candidates[0])


def contained(root: Path, address: str, follow_last: bool) -> tuple[Path, str, os.stat_result]:
    """The path ``address`` names (:func:`pick`), the real path it is checked as, and its stat.

    The real path must lie inside the resolved root: the whole path resolved, or with
    ``follow_last`` False only its directories, so a final symlink is the entry itself (its
    stat not followed). Raises ``InputError`` when it lies outside, is missing or cannot be
    looked up.
    """
    real_root = os.path.realpath(root)
    label, shown_root = plain(address), plain(root.as_posix())  # for messages only
    try:  # lookup raises for a directory that cannot be searched, on every Python
        path = pick(root, address, follow_symlinks=follow_last)
        real = (os.path.realpath(path) if follow_last
                else os.path.join(os.path.realpath(path.parent), path.name))
        if not inside(real_root, real):
            where = "leads outside" if inside(root, path) else "is not under"  # via a symlink
            raise InputError(f"{label} {where} the runs root {shown_root}/")
        found = lookup(path if follow_last else real, follow_symlinks=follow_last)
    except OSError as exc:
        raise InputError(f"{label}: {read_error_reason(exc)}") from exc
    if found is None:
        raise InputError(f"no file {label} under the runs root {shown_root}/")
    return path, real, found


def resolve(root: Path, address: str) -> tuple[Path, Path]:
    """The file ``address`` names, and the root its path is relative to (both absolute).

    ``address`` is a path relative to the root (as ``runs list`` prints it), or an absolute or
    working-directory path; once symlinks are resolved it must lie inside the resolved root, so
    nothing outside the root is read. Raises ``InputError`` otherwise.
    """
    path, real, found = contained(root, address, follow_last=True)
    label = plain(address)
    if stat.S_ISDIR(found.st_mode):
        raise InputError(f"{label} is a directory; runs show takes one artifact file")
    if not stat.S_ISREG(found.st_mode):
        raise InputError(f"{label} is not a regular file")
    spelled, base = path.absolute(), root.absolute()  # not abspath: `link/..` must stay as opened
    if ".." not in spelled.parts + base.parts and inside(root, spelled):  # the name list prints
        return spelled, base
    return Path(real), Path(os.path.realpath(root))


def _version(path: Path, address: str) -> str:
    label = plain(address)
    try:
        version = head_version(path)
    except OSError as exc:
        raise InputError(f"{label}: {read_error_reason(exc)}") from exc
    if version is None:
        raise InputError(f"{label} is not an artifact: it does not open with a schema_version")
    if version not in VERSION_KINDS:
        raise InputError(f"{label} is not an artifact of a registered kind: "
                         f"schema_version {plain(version)}")
    return version


def _siblings(shown: Shown, path: Path, real_root: str) -> None:
    if not inside(real_root, os.path.realpath(path.parent)):  # reached through a link out and back
        path = Path(os.path.realpath(path))  # list the artifact's own directory, inside the root
    try:
        with os.scandir(path.parent) as listing:
            entries = sorted((e for e in listing if e.name != path.name), key=lambda e: e.name)
    except OSError as exc:
        shown.siblings_error = f"cannot list: {exc.strerror or exc}"
        return
    shown.siblings_total = len(entries)
    for entry in entries[:MAX_SIBLINGS]:
        try:
            if entry.is_dir():
                shown.siblings.append(Sibling(entry.name + "/"))
                continue
            readable = (entry.name.lower().endswith(".json") and entry.is_file()  # not a FIFO
                        and (not entry.is_symlink()
                             or inside(real_root, os.path.realpath(entry.path))))
            version = head_version(Path(entry.path)) if readable else None
        except OSError:  # a link loop, or an entry it may not stat: named, not read
            version = None
        shown.siblings.append(Sibling(entry.name, version))


def show(root: Path, address: str) -> Shown:
    """The artifact ``address`` names under ``root``, checked against its schema.

    Raises ``InputError`` when ``address`` is outside the root, missing, a directory, not an
    artifact of a registered kind, or not readable as one.
    """
    path, base = resolve(root, address)
    version = _version(path, address)
    kind = VERSION_KINDS[version]
    try:
        data = load_document(path, version)
        artifact = read_artifact(base, path, version, data)
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"{plain(address)}: {read_error_reason(exc)}") from exc
    schema = schema_version_for(kind, data)
    shown = Shown(artifact=artifact, schema=schema,
                  errors=schema_errors(schema, data) + summary_errors(kind, data),
                  contents=contents(kind, data))
    _siblings(shown, path, os.path.realpath(root))
    return shown


@dataclass
class ShownRun:
    """What ``runs show RUN_ID`` prints: the artifacts that carry the ``run_id``, newest first,
    and the files under the root that could not be read (one of them may belong to the run)."""

    run_id: str
    artifacts: list[Artifact]
    unreadable: list[Unreadable]


def names_a_run(root: Path, address: str) -> bool:
    """Whether ``address`` may mean a run: a run id that names no file ``runs show`` could open.

    It looks at the path :func:`resolve` would open (:func:`pick`). An artifact file there,
    inside the root, is shown instead of the run; so is a name that cannot be looked up or read,
    and a file that is not a regular one, so the path check names the reason. A directory (a
    run's own, say), a path outside the root, a missing one and a regular file that is not an
    artifact of a registered kind (a text file of that name) do not stop it.
    """
    if not is_run_id(address):
        return False
    try:
        path = pick(root, address)
        found = lookup(path)
        if not found or stat.S_ISDIR(found.st_mode):
            return True
        if not inside(os.path.realpath(root), os.path.realpath(path)):
            return True
        if not stat.S_ISREG(found.st_mode):  # a FIFO is not opened: the path check says why
            return False
        return head_version(path) not in VERSION_KINDS
    except OSError:  # no permission to look or read: the path check reports it
        return False


def find_run(root: Path, address: str) -> ShownRun | None:
    """The run ``address`` names when it is a run id that names no openable file and some
    artifact under ``root`` has it; ``None`` when ``address`` is to be read as a path.

    Raises ``InputError`` when ``address`` names neither a run nor anything on disk.
    """
    if not names_a_run(root, address):
        return None
    result = scan(root)
    found = [a for a in result.artifacts if a.run_id == address]
    if found:
        found += listed_inputs(root, found, result.artifacts)
        return ShownRun(run_id=address, artifacts=found, unreadable=result.unreadable)
    if any(os.path.lexists(p) for p in (root / address, address)):
        return None  # a directory, a path outside the root: the path check says which
    shown_root = plain(root.as_posix())
    unlisted = next((u for u in result.unreadable if u.path == Path(".")), None)
    if unlisted:  # the scan saw nothing at all
        raise InputError(f"the runs root {shown_root}/ cannot be listed, so run_id "
                         f"{plain(address)} cannot be looked up ({plain(unlisted.reason)})")
    unread = len(result.unreadable)
    note = (f"; {unread} {'entry' if unread == 1 else 'entries'} under the root could not be read"
            if unread else "")
    raise InputError(f"no file {plain(address)} under the runs root {shown_root}/, "
                     f"and no artifact there has that run_id{note}")


def listed_inputs(root: Path, run: list[Artifact], artifacts: list[Artifact]) -> list[Artifact]:
    """The artifacts of an input kind (``questions``: :data:`dokimi.artifacts.INPUT_KINDS`) that the ``run.json``
    of ``run``'s own directory lists: they carry no ``run_id``, so only that record puts them in the run
    (docs/run-directories.md, `eval questions`). ``artifacts`` are the scan's; a run.json that cannot be read or
    is not a run record adds none."""
    from dokimi.runs.rundir import RUN_FILE

    listed: dict[Path, str] = {}
    for home in {a.path.parent for a in run if a.kind == "run" and a.path.name == RUN_FILE}:
        try:
            entries = json.loads((root / home / RUN_FILE).read_text(encoding="utf-8"))["artifacts"]
            listed.update({home / e["path"]: e["kind"] for e in entries if e["kind"] in INPUT_KINDS})
        except (OSError, ValueError, RecursionError, KeyError, TypeError):  # the scan reports the record's problem
            continue
    return [a for a in artifacts if a.run_id is None and listed.get(a.path) == a.kind]


def show_target(root: Path, address: str) -> Shown | ShownRun:
    """The run :func:`find_run` finds for ``address``; otherwise the artifact, as :func:`show`
    finds it. Raises ``InputError`` as both do.
    """
    return find_run(root, address) or show(root, address)
