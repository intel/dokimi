# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run directory as one file: ``runs export`` writes it, ``runs import`` checks it and unpacks
it under the runs root (#94 §2.3, R3), so a baseline survives an ephemeral CI runner.

A bundle is a gzipped tar of ``bundle.json`` (``run_bundle.v1``), then the run's files under
``run/``: ``run.json`` and every artifact it lists. ``bundle.json`` names the run, its address
(the plan's ``plan_digest`` and the sha256 of ``result.v1.json``) and the sha256 and size of each
file. Import trusts none of it: it reads only regular members at the paths ``bundle.json`` lists,
up to :data:`MAX_BYTES`, checks each hash, each artifact's schema and the plan digest, and writes
nothing until all of it holds. Layout and rules: ``docs/runs.md``. Nothing here prints or exits.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import tarfile
import unicodedata
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, cast

from dokimi.artifacts import (
    INPUT_KINDS,
    SCHEMA_VERSIONS,
    ArtifactValidationError,
    is_run_id,
    schema_errors,
    validate_artifact,
)
from dokimi.runner.plan import plan_digest
from dokimi.runs import baseline
from dokimi.runs.rundir import RUN_FILE
from dokimi.runs.scan import artifact_version, inside, is_link, plain, read_error_reason, scan
from dokimi.files import InputError

MANIFEST = "bundle.json"
SCHEMA = "run_bundle.v1"
PREFIX = "run/"  # the run's files, so no artifact name can clash with bundle.json
#: The run's files together, uncompressed: what an import reads into memory at most.
MAX_BYTES = 256 * 1024 * 1024
_MAX_MANIFEST = 1024 * 1024
_SLACK = 8 * 1024 * 1024  # tar headers and padding read past the files' bytes
_BASELINE = "baseline:"
_UNSAFE = re.compile(r'[\\:<>"|?*\x00-\x1f]')  # what Windows refuses in a name; run.v1 refuses \ and :
#: The names Windows reads as a device, with any extension (``CON.json``) and in any case: the set of
#: CPython's ``ntpath.isreserved`` (3.13), and COM0 and LPT0.
_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                      *(f"{p}{d}" for p in ("COM", "LPT") for d in "0123456789\u00b9\u00b2\u00b3")})
_MEMBER_KINDS = {tarfile.SYMTYPE: "a symlink", tarfile.LNKTYPE: "a hard link", tarfile.CHRTYPE: "a device",
                 tarfile.BLKTYPE: "a device", tarfile.FIFOTYPE: "a FIFO", tarfile.DIRTYPE: "a directory"}


@dataclass(frozen=True)
class Bundle:
    """A run's files, checked: each path relative to the run directory, and its bytes."""

    run_id: str
    name: str | None
    plan_digest: str
    result_sha256: str
    files: dict[str, bytes] = field(repr=False)

    @property
    def directory(self) -> str:
        """Its directory under the runs root: the run's name, else its run_id (docs/run-directories.md)."""
        return self.name or self.run_id

    @property
    def size_bytes(self) -> int:
        return sum(len(data) for data in self.files.values())


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_path(path: str) -> bool:
    """Whether ``path`` names a file inside a directory on every platform: segments joined by ``/``,
    none empty, ``..`` or ending in ``.`` or a space (Windows drops those), none a Windows device name
    (``CON``, ``nul.json``), and no ``\\``, ``:``, ``<>"|?*`` or control character."""
    return not _UNSAFE.search(path) and all(
        part and not part.endswith((".", " ")) and part.split(".")[0].rstrip(" ").upper() not in _DEVICES
        for part in path.split("/"))


def _check_paths(paths: Iterable[str], where: str) -> None:
    """Raise ``InputError`` for a path :func:`safe_path` refuses, one listed twice, two that differ
    only in case or Unicode normalization (Windows or macOS would write both to one file), and one
    under another listed path, which no directory can hold."""
    folded: dict[str, str] = {}
    for path in paths:
        if not safe_path(path):
            raise InputError(f"{where}: the path {plain(path)!r} would leave the run directory or cannot name "
                             "a file on every platform: a bundle holds relative paths joined by '/', with no "
                             "'.' or '..' segment (docs/runs.md)")
        key = unicodedata.normalize("NFC", path).casefold()  # macOS also reads NFC and NFD as one name
        other = folded.get(key)
        if other == path:
            raise InputError(f"{where}: {plain(path)} is listed twice")
        folded[key] = path
        if other is not None:
            how = ("in case, which Windows and macOS read" if other.casefold() == path.casefold()
                   else "in Unicode normalization, which macOS reads")
            raise InputError(f"{where}: {plain(path)} and {plain(other)} differ only {how} as one file")
    for key, path in folded.items():  # no directory holds a file and a file under that name
        parents = ("/".join(key.split("/")[:end]) for end in range(1, key.count("/") + 1))
        parent = next((folded[p] for p in parents if p in folded), None)
        if parent is not None:
            raise InputError(f"{where}: {plain(parent)} is a file, so {plain(path)} cannot be a file under it")
    _check_directories(folded.values(), where)


def _check_directories(paths: Iterable[str], where: str) -> None:
    """Raise ``InputError`` for two spellings of one directory (``Sub/a.json``, ``sub/b.json``):
    Windows and macOS make one directory of them, so the run read back would not have the bundle's
    paths, and importing it again would refuse it."""
    spelled: dict[str, str] = {}
    for path in paths:
        parts = path.split("/")[:-1]
        for end in range(1, len(parts) + 1):
            directory = "/".join(parts[:end])
            other = spelled.setdefault(unicodedata.normalize("NFC", directory).casefold(), directory)
            if other != directory:
                raise InputError(f"{where}: {plain(path)} spells the directory {plain(other)} as "
                                 f"{plain(directory)}, which Windows and macOS read as one directory")


def _document(files: Mapping[str, bytes], path: str, kind: str, where: str) -> dict[str, Any]:
    """The file at ``path`` as a ``kind`` artifact. Raises ``InputError`` when it is not one."""
    try:
        data = json.loads(files[path].decode("utf-8"))
    except (ValueError, RecursionError) as exc:  # not UTF-8, not JSON, nested past what Python reads
        raise InputError(f"{where}: {plain(path)}: {read_error_reason(exc)}") from exc
    if not isinstance(data, dict):
        raise InputError(f"{where}: {plain(path)} is not a {kind} artifact: not a JSON object")
    try:
        validate_artifact(kind, data)
    except ArtifactValidationError as exc:
        raise InputError(f"{where}: {plain(path)} is not a valid {kind} artifact: {exc}") from exc
    if artifact_version(path.rsplit("/", 1)[-1], files[path]) != data["schema_version"]:
        raise InputError(f"{where}: {plain(path)} is a {kind} artifact runs list would not find, so its run "
                         "could not be exported again: an artifact's name ends in .json and its JSON opens "
                         "with its schema_version, as dokimi writes it")
    return data


def _listed(run: dict[str, Any], files: Mapping[str, bytes], where: str) -> dict[str, str]:
    """The artifacts ``run.json`` lists, path -> kind, which must be the bundle's files but run.json."""
    listed = {entry["path"]: entry["kind"] for entry in run["artifacts"]}
    if len(listed) != len(run["artifacts"]):
        raise InputError(f"{where}: run.json lists one path twice")
    unknown = sorted(kind for kind in listed.values() if kind not in SCHEMA_VERSIONS)
    if unknown:
        raise InputError(f"{where}: run.json lists an artifact of the unknown kind {plain(unknown[0])!r}")
    if "run" in listed.values():  # rundir._OWN_KINDS: export could never write it back
        raise InputError(f"{where}: run.json lists a run record: a run directory holds one, its {RUN_FILE}")
    missing = sorted(set(listed) - set(files))
    if missing:
        raise InputError(f"{where}: run.json lists {plain(missing[0])}, which the run does not hold")
    extra = sorted(set(files) - {RUN_FILE, *listed})
    if extra:
        raise InputError(f"{where}: {plain(extra[0])} is not an artifact run.json lists")
    for kind in ("plan", "result"):
        count = sum(1 for k in listed.values() if k == kind)
        if count != 1:  # the address is the plan's digest and the result's sha (#94 §2.3)
            raise InputError(f"{where}: run.json lists {count} {kind} artifacts: a bundle moves a run with "
                             "one plan and its result")
    return listed


def verified(files: Mapping[str, bytes], where: str) -> Bundle:
    """``files`` (path relative to the run directory -> bytes) as a :class:`Bundle`, once they are
    a run: a valid ``run.json`` with a ``run_id``, exactly the artifacts it lists, each valid for its
    kind and carrying that ``run_id`` (an input kind carries none), and a result of the plan beside it.

    Raises ``InputError``, its message led by ``where``, for the first thing that does not hold.
    """
    _check_paths(files, where)
    if RUN_FILE not in files:
        raise InputError(f"{where}: no {RUN_FILE}: a bundle moves a run directory (docs/run-directories.md)")
    run = _document(files, RUN_FILE, "run", where)
    run_id = run.get("run_id")
    if not is_run_id(run_id):
        raise InputError(f"{where}: {RUN_FILE} carries no run_id: it was saved before the run envelope")
    directory = run["name"] or str(run_id)  # what names its directory under the runs root
    if not safe_path(directory):
        raise InputError(f"{where}: the run's directory {plain(directory)!r} cannot be made on every "
                         "platform: Windows reads it as a device or drops its last '.'")
    listed = _listed(run, files, where)
    by_kind: dict[str, dict[str, Any]] = {}
    for path, kind in listed.items():
        data = _document(files, path, kind, where)
        if kind not in INPUT_KINDS and data.get("run_id") != run_id:  # docs/run-directories.md: one run's envelope
            raise InputError(f"{where}: {plain(path)} carries the run_id {plain(str(data.get('run_id')))}, "
                             f"not the run's {run_id}")
        by_kind[kind] = data
    digest, result_path = plan_digest(by_kind["plan"]), next(p for p, k in listed.items() if k == "result")
    if by_kind["result"]["plan_digest"] != digest:
        raise InputError(f"{where}: {plain(result_path)} is the result of the plan "
                         f"{plain(by_kind['result']['plan_digest'])}, not of the run's plan {digest}")
    return Bundle(str(run_id), run["name"], digest, _sha256(files[result_path]), dict(files))


def manifest(bundle: Bundle) -> dict[str, Any]:
    """The ``bundle.json`` of ``bundle``."""
    return {"schema_version": SCHEMA, "run_id": bundle.run_id, "name": bundle.name,
            "plan_digest": bundle.plan_digest, "result_sha256": bundle.result_sha256,
            "files": [{"path": path, "sha256": _sha256(data), "size_bytes": len(data)}
                      for path, data in sorted(bundle.files.items())]}


def _manifest_bytes(bundle: Bundle) -> bytes:
    return (json.dumps(manifest(bundle), indent=2) + "\n").encode("utf-8", errors="replace")


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)  # mtime 0, owner 0, no names: the same run makes the same tar
    info.size, info.mode = len(data), 0o644
    tar.addfile(info, io.BytesIO(data))


def write(bundle: Bundle, out: IO[bytes]) -> None:
    """Write ``bundle`` to ``out``: ``bundle.json``, then the run's files by path, with no time, owner
    or mode of their own, so one run always makes the same tar (the gzip bytes are zlib's: another
    zlib build may compress it to others; ``bundle.json`` stays the same)."""
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as zipped, \
            tarfile.open(fileobj=zipped, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        _add(tar, MANIFEST, _manifest_bytes(bundle))
        for path in sorted(bundle.files):
            _add(tar, PREFIX + path, bundle.files[path])


@dataclass(frozen=True)
class Collected:
    """A run read for export: its bundle, its directory (relative to the root), the artifacts that
    carry its run_id but are not in it, and the other files of its directory it leaves out (run.json
    lists neither), and the directories of it that could not be listed, so a file in one is not counted."""

    bundle: Bundle
    directory: Path
    left_out: list[Path]
    unlisted: list[Path]
    unreadable: list[Path]


def resolve(root: Path, target: str) -> str:
    """The run_id ``target`` names: a run_id, or ``baseline:NAME``, the run that baseline points to.
    Raises ``InputError`` for neither, and for a baseline that is not there."""
    if not target.startswith(_BASELINE):
        if not is_run_id(target):
            raise InputError(f"{plain(target)!r} is not a run id, nor baseline:NAME")
        return target
    name = baseline.check_name(target[len(_BASELINE):])
    listing = baseline.listed(root)
    pointer = next((p for p in listing.pointers if p.name == name), None)
    if pointer is None:
        unread = len(listing.unreadable)
        note = f"; {unread} {'entry' if unread == 1 else 'entries'} of .baselines/ could not be read" if unread else ""
        raise InputError(f"no baseline {name} under the runs root {plain(root.as_posix())}/{note}")
    return pointer.run_id


def _run_record(root: Path, run_id: str) -> tuple[Path, list[Path]]:
    """The ``run.json`` (relative to the root) of ``run_id``, and every artifact in the run (``Artifact.run``)."""
    result = scan(root)
    found = [a for a in result.artifacts if a.run == run_id]
    records = [a.path for a in found if a.kind == "run" and a.path.name == RUN_FILE]
    if not found:
        unread = len(result.unreadable)
        note = f"; {unread} {'entry' if unread == 1 else 'entries'} under the root could not be read" if unread else ""
        raise InputError(f"no artifact under the runs root {plain(root.as_posix())}/ has the run_id {run_id}{note}")
    if not records:
        raise InputError(f"run {run_id} has no run directory: none of its {len(found)} artifacts is a "
                         f"{RUN_FILE}, and a bundle moves a run directory (docs/run-directories.md)")
    if len(records) > 1:
        raise InputError(f"run {run_id} has {len(records)} {RUN_FILE} files under the root "
                         f"({', '.join(plain(p.as_posix()) for p in records)}): which is its directory is not known")
    return records[0], [a.path for a in found]


def _read_file(directory: Path, path: str, budget: int, where: str) -> bytes:
    """The regular file ``path`` in ``directory``, at most ``budget`` bytes. Raises ``InputError``."""
    file = directory / path
    if not inside(os.path.realpath(directory), os.path.realpath(file)):
        raise InputError(f"{where}: {plain(path)} leads out of the run directory")
    try:
        found = os.lstat(file)
        if not stat.S_ISREG(found.st_mode):
            raise InputError(f"{where}: {plain(path)} is not a regular file (a link, a FIFO or a device)")
        if found.st_size > budget:
            raise InputError(f"{where}: the run's files are over {MAX_BYTES:,} bytes, the cap of a bundle")
        return file.read_bytes()
    except FileNotFoundError as exc:
        raise InputError(f"{where}: {RUN_FILE} lists {plain(path)}, which is not there") from exc
    except OSError as exc:
        raise InputError(f"{where}: {plain(path)}: {read_error_reason(exc)}") from exc


def collect(root: Path, run_id: str) -> Collected:
    """The run directory of ``run_id`` under ``root``, read and checked as :func:`verified` checks a
    bundle on import, so an export never writes one that import refuses. Raises ``InputError``."""
    record, carried = _run_record(root, run_id)
    where = f"run {run_id}"
    directory = root / record.parent
    files = {RUN_FILE: _read_file(directory, RUN_FILE, MAX_BYTES, where)}
    run = _document(files, RUN_FILE, "run", where)
    paths = [entry["path"] for entry in run["artifacts"]]
    _check_paths(paths, where)
    for path in paths:
        files[path] = _read_file(directory, path, MAX_BYTES - sum(map(len, files.values())), where)
    bundle = verified(files, where)
    _check_manifest(manifest(bundle), where)  # what import checks first: past its caps no import could read it
    size = len(_manifest_bytes(bundle))
    if size > _MAX_MANIFEST:
        raise InputError(f"{where}: its {MANIFEST} would be {size:,} bytes, past the {_MAX_MANIFEST:,} "
                         "an import reads")
    held = {record.parent / path for path in bundle.files}
    left_out = [p for p in carried if p not in held]
    unlisted, unreadable = _unlisted(directory, record.parent, held | set(left_out))
    return Collected(bundle, record.parent, left_out, unlisted, unreadable)


def _unlisted(directory: Path, prefix: Path, known: set[Path]) -> tuple[list[Path], list[Path]]:
    """The files in ``directory`` (``prefix`` under the root) not in ``known``, and the directories
    of it that cannot be listed, each by path."""
    skipped: list[Path] = []

    def note(exc: OSError) -> None:
        skipped.append(prefix / Path(str(exc.filename)).relative_to(directory))

    found = (prefix / Path(top, name).relative_to(directory)
             for top, _, names in os.walk(directory, onerror=note) for name in names)
    return sorted(path for path in found if path not in known), sorted(skipped)


class _Capped(io.RawIOBase):
    """A reader of ``stream`` that refuses to read past ``limit`` bytes: a gzip bomb stops there."""

    def __init__(self, stream: io.BufferedIOBase, limit: int, where: str) -> None:
        self._stream, self._left, self._where = stream, limit, where

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        want = self._left + 1 if size is None or size < 0 else min(size, self._left + 1)
        data = self._stream.read(want)
        self._left -= len(data)
        if self._left < 0:
            raise InputError(f"{self._where}: over {MAX_BYTES:,} bytes once unpacked, the cap of a bundle")
        return data


def _check_member(member: tarfile.TarInfo, where: str) -> None:
    """Refuse a member that is not a regular file, and one whose path would leave the run directory."""
    if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
        what = _MEMBER_KINDS.get(member.type, f"of tar type {member.type!r}")
        raise InputError(f"{where}: member {plain(member.name)} is {what}, not a regular file: a bundle "
                         "holds only files (docs/runs.md)")
    inner = member.name[len(PREFIX):] if member.name.startswith(PREFIX) else member.name
    if not safe_path(inner):
        raise InputError(f"{where}: member {plain(member.name)} would leave the run directory: a bundle "
                         "holds relative paths joined by '/', with no '.' or '..' segment (docs/runs.md)")


def _member_bytes(tar: tarfile.TarFile, member: tarfile.TarInfo, budget: int, where: str) -> bytes:
    if member.size > budget:
        raise InputError(f"{where}: member {plain(member.name)} ({member.size:,} bytes) is past the cap of "
                         f"{MAX_BYTES:,} bytes for a bundle's files, or of {_MAX_MANIFEST:,} for {MANIFEST}")
    return cast(IO[bytes], tar.extractfile(member)).read()  # a regular member always has its data


def _check_manifest(document: object, where: str) -> None:
    """Raise ``InputError`` when ``document`` is not a ``run_bundle.v1`` manifest (its item and length caps too)."""
    errors = schema_errors(SCHEMA, document)
    if errors:
        more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
        raise InputError(f"{where}: {MANIFEST} is not a {SCHEMA} manifest: {plain(errors[0])}{more}")


def _read_manifest(data: bytes, where: str) -> dict[str, Any]:
    """``bundle.json``, a ``run_bundle.v1`` document with paths a bundle may hold. Raises ``InputError``."""
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{where}: {MANIFEST}: {read_error_reason(exc)}") from exc
    _check_manifest(document, where)
    _check_paths([entry["path"] for entry in document["files"]], where)
    return dict(document)


def _members(tar: tarfile.TarFile, where: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """``bundle.json`` (the first member) and the run's files, each one it lists, matching its hash."""
    members = iter(tar)  # one pass: a stream is read once
    first = next(members, None)
    if first is None:
        raise InputError(f"{where}: an empty tar, with no {MANIFEST}")
    _check_member(first, where)
    if first.name != MANIFEST:
        raise InputError(f"{where}: the first member is {plain(first.name)}, not {MANIFEST}")
    listing = _read_manifest(_member_bytes(tar, first, _MAX_MANIFEST, where), where)
    expected = {PREFIX + entry["path"]: entry for entry in listing["files"]}
    files: dict[str, bytes] = {}
    for member in members:
        _check_member(member, where)
        entry = expected.get(member.name)
        if entry is None or entry["path"] in files:
            raise InputError(f"{where}: member {plain(member.name)} is not a file {MANIFEST} lists, or is "
                             "there twice")
        data = _member_bytes(tar, member, MAX_BYTES - sum(map(len, files.values())), where)
        if len(data) != entry["size_bytes"] or _sha256(data) != entry["sha256"]:
            raise InputError(f"{where}: member {plain(member.name)} does not match its sha256 and size in "
                             f"{MANIFEST}: it changed since the export")
        files[entry["path"]] = data
    missing = sorted(set(expected) - {PREFIX + path for path in files})
    if missing:
        raise InputError(f"{where}: {MANIFEST} lists {plain(missing[0])}, which the bundle does not hold")
    return listing, files


def read(path: Path) -> Bundle:
    """The bundle at ``path``, checked: every member against ``bundle.json``, then the run as
    :func:`verified` checks it, then ``bundle.json``'s run and address against the run's.

    Raises ``InputError`` for a file that cannot be read, is not a gzipped tar, or fails a check.
    """
    where = plain(path.as_posix())
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):  # opening a FIFO would wait for a writer
            raise InputError(f"{where}: not a regular file (a directory, a FIFO or a device)")
        raw = open(path, "rb")  # noqa: SIM115 - closed by the with below
    except OSError as exc:
        raise InputError(f"{where}: {read_error_reason(exc)}") from exc
    with raw:
        try:
            with gzip.GzipFile(fileobj=raw, mode="rb") as unzipped, \
                    tarfile.open(fileobj=cast(IO[bytes], _Capped(unzipped, MAX_BYTES + _SLACK, where)), mode="r|") as tar:
                listing, files = _members(tar, where)
        except InputError:
            raise
        # tarfile parses some header fields (a PAX sparse map) with int(): a bad one is a ValueError
        except (OSError, EOFError, ValueError, zlib.error, tarfile.TarError) as exc:
            raise InputError(f"{where}: not a run bundle (a gzipped tar): {exc}") from exc
    bundle = verified(files, where)
    for key, value in (("run_id", bundle.run_id), ("name", bundle.name),
                       ("plan_digest", bundle.plan_digest), ("result_sha256", bundle.result_sha256)):
        if listing[key] != value:
            raise InputError(f"{where}: {MANIFEST} gives {key} {plain(str(listing[key]))}, but the run in "
                             f"the bundle has {plain(str(value))}")
    return bundle


@dataclass(frozen=True)
class Installed:
    """Where :func:`install` put a run (relative to the root), and whether it wrote it: ``False``
    when that run was there already, identical."""

    path: Path
    written: bool


def _first_difference(directory: Path, bundle: Bundle) -> str | None:
    """The first file of ``bundle`` (by path) that is not a regular file in ``directory`` with the same
    bytes; ``None`` when there is none."""
    for path, data in sorted(bundle.files.items()):
        try:
            if not stat.S_ISREG(os.lstat(directory / path).st_mode) or (directory / path).read_bytes() != data:
                return path
        except OSError:
            return path
    return None


def _is_empty_dir(path: Path) -> bool:
    """Whether ``path`` is a directory with nothing in it. Raises ``InputError`` when it cannot be inspected or listed."""
    try:
        return not is_link(path) and path.is_dir() and not any(path.iterdir())
    except OSError as exc:
        raise InputError(f"cannot make run directory {plain(path.as_posix())}: {exc.strerror or exc}") from exc


def _publish(target: Path, bundle: Bundle) -> None:
    """Write the run into a directory beside ``target``, then rename it to ``target``: a reader sees
    all of it or none. Raises ``InputError`` when ``target`` holds anything, ``OSError`` as writing does."""
    taken = InputError(f"run directory {plain(target.as_posix())} already exists: an import never writes "
                       "into another run's directory (docs/run-directories.md)")
    if os.path.lexists(target) and not _is_empty_dir(target):
        raise taken
    staging = target.with_name(f".{target.name}.{secrets.token_hex(4)}.import")
    try:
        for path, data in bundle.files.items():
            (staging / path).parent.mkdir(parents=True, exist_ok=True)
            (staging / path).write_bytes(data)
        if os.path.lexists(target):
            target.rmdir()  # empty, as checked: Windows renames no directory onto one
        try:
            os.rename(staging, target)
        except OSError as exc:
            if os.path.lexists(target):  # another run took it since the check
                raise taken from exc
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)  # gone already when the rename went through


def install(root: Path, bundle: Bundle) -> Installed:
    """Write ``bundle``'s run to ``<root>/<name or run_id>``, or nothing when that run is there, identical.

    It holds the baselines' lock (``.baselines/.lock``, :func:`baseline.locked`) from the scan for the
    run_id to the rename, so of two imports of one run_id into one root, under two names or one, the
    second sees the first's run. Raises ``InputError`` when another run has the bundle's run_id under
    ``root`` (an import never replaces a run), the directory holds something or the lock cannot be
    taken, and ``OSError`` when the run cannot be written.
    """
    with baseline.locked(root):
        return _install(root, bundle)


def _install(root: Path, bundle: Bundle) -> Installed:
    target = root / bundle.directory
    carried = [a.path for a in scan(root).artifacts if a.run == bundle.run_id]
    if not carried:
        _publish(target, bundle)
        return Installed(target.relative_to(root), True)
    held = {Path(bundle.directory) / path for path in bundle.files}
    stray = next((path for path in carried if path not in held), None)
    differs = _first_difference(target, bundle)
    if stray is None and differs is None:
        return Installed(target.relative_to(root), False)
    where = (stray or Path(bundle.directory) / str(differs)).as_posix()
    why = "is not in the bundle" if stray else "differs from the bundle's"
    raise InputError(f"run {bundle.run_id} is already under the runs root, and its {plain(where)} {why}: an "
                     "import never replaces a run (runs rm removes it)")
