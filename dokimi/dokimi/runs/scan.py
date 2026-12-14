# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The runs root and the artifacts under it, each told apart by its first bytes.

The root is ``results/`` (relative to the working directory, where most commands write by
default) unless ``DOKIMI_RUNS_DIR`` names another. :func:`scan` walks it once: a file is an
artifact when it opens with a ``schema_version`` of a registered kind, the way
:func:`dokimi.artifacts.save_artifact` writes it, so a large file of another kind is never
parsed just to be skipped. Everything else is counted by why it was skipped, never dropped
silently. Nothing here prints or exits.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from dokimi.artifacts import INPUT_KINDS, is_run_id
from dokimi.runs.kinds import FIELDS, VERSION_KINDS, read_field
from dokimi.files import InputError, is_symlink_loop

ENV_VAR = "DOKIMI_RUNS_DIR"
DEFAULT_ROOT = Path("results")
#: The baseline pointers (:mod:`dokimi.runs.baseline`): not artifacts, so the scan does not walk it.
BASELINE_POINTERS = ".baselines"
#: A run ``runs import`` is writing beside its place (:mod:`dokimi.runs.bundle`), renamed into it
#: once whole: not walked, so no reader sees part of a run. A run's own name never starts with ".".
IMPORT_STAGING = re.compile(r"\.[^/]+\.[0-9a-f]{8}\.import")
#: ``save_artifact`` writes ``{"schema_version": "<kind>.vN", ...`` with ``indent=2``.
HEAD_BYTES = 256
_HEAD = re.compile(rb'\A\s*\{\s*"schema_version"\s*:\s*"([^"\\\x00-\x1f]{1,100})"')


#: What ``Path.exists()`` reads as "not there" on Python 3.11-3.13; any other error is raised.
_ABSENT = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})


def lookup(path: Path | str, follow_symlinks: bool = True) -> os.stat_result | None:
    """``os.stat(path, follow_symlinks=...)``, or ``None`` when nothing is there.

    Raises ``OSError`` for any other error, such as no permission to search a parent: on
    Python 3.14 ``Path.exists()`` returns ``False`` for that, and the reason is lost.
    """
    try:
        return os.stat(path, follow_symlinks=follow_symlinks)
    except OSError as exc:
        if exc.errno in _ABSENT or is_symlink_loop(exc):
            return None
        raise


@dataclass(frozen=True)
class RunsRoot:
    """The directory ``runs`` reads, and whether ``DOKIMI_RUNS_DIR`` chose it."""

    path: Path
    from_env: bool

    def exists(self) -> bool:
        """True when the root is a directory; False when the default root is not there yet.

        Raises :class:`~dokimi.files.InputError` when ``DOKIMI_RUNS_DIR`` names a missing path,
        when the root is something other than a directory, or when it cannot be looked up.
        """
        named = plain(f"{ENV_VAR}={self.path}" if self.from_env else str(self.path))
        try:
            found = lookup(self.path)
        except OSError as exc:  # a parent that cannot be searched
            raise InputError(f"runs root {named}: {read_error_reason(exc)}") from exc
        if found and stat.S_ISDIR(found.st_mode):
            return True
        if found:
            raise InputError(f"runs root {named} is not a directory")
        if self.from_env:
            raise InputError(f"runs root {named} does not exist")
        return False


def runs_root(environ: Mapping[str, str] | None = None) -> RunsRoot:
    """``DOKIMI_RUNS_DIR`` when set and not empty, else ``results/``."""
    value = (os.environ if environ is None else environ).get(ENV_VAR, "")
    return RunsRoot(Path(value), True) if value else RunsRoot(DEFAULT_ROOT, False)


def existing_root() -> RunsRoot:
    """The runs root, which must exist. Raises :class:`~dokimi.files.InputError` otherwise."""
    root = runs_root()
    if not root.exists():
        raise InputError(f"no runs root: {plain(root.path.as_posix())}/ does not exist "
                         f"(DOKIMI_RUNS_DIR names another root)")
    return root


def identity(found: os.stat_result) -> tuple[int, int, int, int]:
    """Device, inode, mtime and size: a file replaced at the same path (a new save) differs."""
    return (found.st_dev, found.st_ino, found.st_mtime_ns, found.st_size)


@dataclass(frozen=True)
class Artifact:
    """One artifact under the root: its kind and what it says it is about."""

    path: Path  # relative to the root
    schema_version: str
    run_id: str | None  # the envelope's (#277); None in a file saved before it, or not a run id
    subjects: tuple[str, ...]
    models: tuple[str, ...]
    generated_at: str | None
    size_bytes: int
    mtime: float
    #: What was read, by :func:`identity`; ``runs rm``/``gc`` remove the path only while it holds that.
    identity: tuple[int, int, int, int] | None = field(default=None, compare=False)
    #: For an input kind with no ``run_id``: the run whose own ``run.json`` lists it (:func:`scan`).
    listed_by: str | None = field(default=None, compare=False)

    @property
    def run(self) -> str | None:
        """The run the artifact is in: its ``run_id``, else the run whose ``run.json`` lists it."""
        return self.run_id or self.listed_by

    @property
    def kind(self) -> str:
        return VERSION_KINDS[self.schema_version]

    @property
    def subject(self) -> str | None:
        return ", ".join(self.subjects) or None

    @property
    def model(self) -> str | None:
        return ", ".join(self.models) or None

    @property
    def recorded_at(self) -> datetime | None:
        """``generated_at`` in UTC (read as UTC if it names no zone); ``None`` if absent, not ISO
        8601 or out of range."""
        try:
            stamp = datetime.fromisoformat(self.generated_at or "")
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(
                timezone.utc)
        except (ValueError, OverflowError):
            return None

    def to_json(self) -> dict:
        """The ``--json`` row."""
        return {"schema_version": self.schema_version, "kind": self.kind, "run_id": self.run_id,
                "subject": self.subject, "model": self.model, "generated_at": self.generated_at,
                "path": self.path.as_posix(), "size_bytes": self.size_bytes}


@dataclass(frozen=True)
class Unreadable:
    """A file or directory under the root that could not be read; ``schema_version`` if known."""

    path: Path
    reason: str
    schema_version: str | None = None

    def to_json(self) -> dict:
        return {"path": self.path.as_posix(), "schema_version": self.schema_version,
                "reason": self.reason}


#: Why a file was skipped (the ``--json`` key) -> how ``runs list`` names it.
SKIP_REASONS = {
    "no_leading_schema_version": "JSON with no leading schema_version",
    "unknown_schema_version": "JSON of an unknown schema_version",
    "temporary": "*.tmp (a save in progress or interrupted)",
    "rejected": "*.rejected (payloads save_artifact refused)",
    "not_json": "not .json",
    "not_a_file": "not a regular file (a FIFO, socket or device)",
    "linked_directory": "symlinked directories and junctions (not walked)",
    "linked_outside": "symlinks to files outside the root (not read)",
}


def inside(root: Path | str, path: Path | str) -> bool:
    """True when ``path`` is ``root`` or under it, as spelled (resolve both first for the target)."""
    base, target = (os.path.normcase(os.path.abspath(p)) for p in (root, path))
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:  # another drive on Windows
        return False


@dataclass
class ScanResult:
    """What :func:`scan` found: the artifacts, newest first, and every file it skipped."""

    root: Path
    artifacts: list[Artifact] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    unknown_versions: Counter[str] = field(default_factory=Counter)
    unreadable: list[Unreadable] = field(default_factory=list)


def plain(text: str) -> str:
    """``text`` with control and separator characters escaped (``\\n``, ``\\x1b``, ``\\u2028``),
    so a file name or a field cannot split a printed line or reach the terminal as an escape."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii")
                   for c in text)


def head_version(path: Path) -> str | None:
    """The ``schema_version`` a file opens with, read from its first bytes; ``None`` if none."""
    with open(path, "rb") as fh:
        return leading_version(fh.read(HEAD_BYTES))


def leading_version(head: bytes) -> str | None:
    """The ``schema_version`` that ``head`` opens with within its first :data:`HEAD_BYTES`; ``None`` if none."""
    match = _HEAD.match(head[:HEAD_BYTES])
    return match.group(1).decode("utf-8", errors="replace") if match else None


def artifact_version(name: str, head: bytes) -> str | None:
    """The ``schema_version`` :func:`scan` reads a file named ``name`` that opens with ``head`` as, or
    ``None`` when it skips the file (by its name, or bytes that do not open with one)."""
    return None if _skip_reason(name) else leading_version(head)


def load_document(path: Path, version: str) -> dict:
    """The JSON object at ``path``, whose first bytes declared ``version``.

    Raises ``OSError`` when it cannot be read and ``ValueError`` when it is not the JSON object
    its first bytes promised.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != version:
        raise ValueError(f"the document does not hold the schema_version {version} it opens with")
    return data


def read_artifact(root: Path, path: Path, version: str, data: dict | None = None) -> Artifact:
    """The artifact at ``path`` (under ``root``) of a known ``version``; ``data`` if already loaded.

    Raises as :func:`load_document` does.
    """
    stat = path.stat()
    data = load_document(path, version) if data is None else data
    kind = VERSION_KINDS[version]
    fields = FIELDS[kind]
    times = read_field(data, fields.time)
    run_id = None if kind in INPUT_KINDS else data.get("run_id")  # an input kind has no envelope
    return Artifact(path=path.relative_to(root), schema_version=version,
                    run_id=run_id if is_run_id(run_id) else None,
                    subjects=read_field(data, fields.subject),
                    models=read_field(data, fields.model),
                    generated_at=times[0] if times else None,
                    size_bytes=stat.st_size, mtime=stat.st_mtime, identity=identity(stat))


def _skip_reason(name: str) -> str | None:
    lower = name.lower()
    if lower.endswith(".tmp"):
        return "temporary"
    if lower.endswith(".rejected"):
        return "rejected"
    return None if lower.endswith(".json") else "not_json"


def read_error_reason(exc: BaseException) -> str:
    """Why a file could not be read, in one line."""
    if isinstance(exc, OSError) and exc.strerror:
        return f"cannot read: {exc.strerror}"
    if isinstance(exc, UnicodeDecodeError):
        return "not UTF-8"
    if isinstance(exc, json.JSONDecodeError):
        return f"not valid JSON: {exc.msg} at line {exc.lineno}"
    return str(exc)


def _scan_file(result: ScanResult, path: Path, real_root: str) -> None:
    rel = path.relative_to(result.root)
    skip = _skip_reason(path.name)
    if skip:
        result.skipped[skip] += 1
        return
    try:
        if path.is_symlink() and not inside(real_root, os.path.realpath(path)):
            result.skipped["linked_outside"] += 1
            return
        regular = stat.S_ISREG(path.stat().st_mode)  # opening a FIFO would block
        version = head_version(path) if regular else None
    except OSError as exc:
        result.unreadable.append(Unreadable(rel, read_error_reason(exc)))
        return
    if not regular:
        result.skipped["not_a_file"] += 1
    elif version is None:
        result.skipped["no_leading_schema_version"] += 1
    elif version not in VERSION_KINDS:
        result.skipped["unknown_schema_version"] += 1
        result.unknown_versions[version] += 1
    else:
        try:
            result.artifacts.append(read_artifact(result.root, path, version))
        except (OSError, ValueError, RecursionError) as exc:
            result.unreadable.append(Unreadable(rel, read_error_reason(exc), version))


#: ``st_reparse_tag`` of a Windows directory junction (``stat.IO_REPARSE_TAG_MOUNT_POINT``).
_JUNCTION_TAG = 0xA0000003


def is_link(path: Path) -> bool:
    """A symlink, or a Windows junction (os.walk descends into junctions on Python 3.11-3.13)."""
    try:
        if path.is_symlink():
            return True
        return getattr(os.lstat(path), "st_reparse_tag", 0) == _JUNCTION_TAG
    except OSError:  # a directory listed but not searchable: os.walk reports it when it enters
        return False


def timestamp(artifact: Artifact) -> float:
    """The time the artifact records, in POSIX seconds; its file's mtime when it records none."""
    stamp = artifact.recorded_at
    return stamp.timestamp() if stamp else artifact.mtime


def newest_first(artifacts: list[Artifact]) -> list[Artifact]:
    """By :func:`timestamp`, then path."""
    return sorted(artifacts, key=lambda a: (-timestamp(a), a.path.as_posix()))


def scan(root: Path) -> ScanResult:
    """Every artifact under ``root`` (a directory), newest first. Symlinked directories, the root's
    ``.baselines`` and the runs an import is still writing are not walked, and a file symlink is read
    only when it resolves inside the root."""
    result = ScanResult(root=root)
    real_root = os.path.realpath(root)

    def unlisted(exc: OSError) -> None:
        where = Path(exc.filename).relative_to(root) if exc.filename else Path(".")
        result.unreadable.append(Unreadable(where, f"cannot list: {exc.strerror or exc}"))

    for directory, dirnames, filenames in os.walk(root, onerror=unlisted):
        base = Path(directory)
        linked = {d for d in dirnames if is_link(base / d)}
        result.skipped["linked_directory"] += len(linked)
        dirnames[:] = sorted(d for d in dirnames if d not in linked
                             and not (base == root and (d == BASELINE_POINTERS or IMPORT_STAGING.fullmatch(d))))
        for name in sorted(filenames):
            _scan_file(result, base / name, real_root)
    result.artifacts = newest_first(_adopt_listed(root, result.artifacts))
    result.skipped = +result.skipped  # drop the zero counts
    return result


def _adopt_listed(root: Path, artifacts: list[Artifact]) -> list[Artifact]:
    """``artifacts`` with each one of an input kind (``questions``: :data:`dokimi.artifacts.INPUT_KINDS`) that the
    ``run.json`` of its directory lists marked ``listed_by`` that run: it carries no ``run_id``, so only that record
    puts it in the run (docs/run-directories.md, `eval questions`). A run.json that cannot be read or is not a run
    record marks none."""
    listed: dict[tuple[Path, str], str] = {}
    for record in artifacts:
        if record.kind != "run" or record.path.name != "run.json" or record.run_id is None:
            continue
        try:
            entries = json.loads((root / record.path).read_text(encoding="utf-8"))["artifacts"]
            listed.update({(record.path.parent / e["path"], e["kind"]): record.run_id
                           for e in entries if e["kind"] in INPUT_KINDS})
        except (OSError, ValueError, RecursionError, KeyError, TypeError):  # the scan reports the record's problem
            continue
    return [replace(a, listed_by=listed.get((a.path, a.kind))) if a.run_id is None else a for a in artifacts]


def by_run(artifacts: list[Artifact]) -> list[list[Artifact]]:
    """``artifacts`` in groups, one per run (:attr:`Artifact.run`), in their order (newest first from :func:`scan`).

    A group stands where its first artifact stood, so the runs are newest first too, and keeps
    the order of its artifacts. An artifact in no run is a group of its own.
    """
    groups: list[list[Artifact]] = []
    runs: dict[str, list[Artifact]] = {}
    for artifact in artifacts:
        if artifact.run is None:
            groups.append([artifact])
            continue
        if artifact.run not in runs:
            runs[artifact.run] = []
            groups.append(runs[artifact.run])
        runs[artifact.run].append(artifact)
    return groups


def select(artifacts: list[Artifact], kinds: list[str] | None = None,
           subject: str | None = None) -> list[Artifact]:
    """The artifacts of one of ``kinds`` (all when none) that name exactly ``subject`` (if given)."""
    return [a for a in artifacts
            if (not kinds or a.kind in kinds) and (subject is None or subject in a.subjects)]
