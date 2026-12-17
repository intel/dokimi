# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stage and publish an approved Markdown change with a source check and a recovery directory."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from contextlib import suppress
from pathlib import Path
from typing import Any

from dokimi.digest_entries import listed_entries
from dokimi.files import InputError
from dokimi.memory.inventory import Notes
from dokimi.memory.snapshots import entry_stat, read_snapshot
from dokimi.memory.store import ARCHIVE_DIR


FileState = tuple[int, int, int, str]


class PublishConflict(ValueError):
    """The live directory cannot be updated under the approved snapshot."""


def _regular(path: Path) -> os.stat_result:
    info = entry_stat(path)
    if not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise InputError(f"{path}: a Dream transaction needs a directory or a regular file without hard links")
    return info


def _file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _check_entry(path: Path) -> bool:
    _regular(path)
    return False


def _tree(path: Path) -> dict[str, FileState]:
    root = entry_stat(path)
    if not stat.S_ISDIR(root.st_mode):
        raise InputError(f"{path}: not a memory directory")
    tree = {".": (root.st_mode, root.st_uid, root.st_gid, "")}
    for item in listed_entries(path, drop=_check_entry):
        info = _regular(item)
        content = _file_digest(item) if stat.S_ISREG(info.st_mode) else ""
        tree[item.relative_to(path).as_posix()] = info.st_mode, info.st_uid, info.st_gid, content
    return tree


def _relocate(stage: Path, source: Notes, target: Notes) -> Notes:
    """Move unchanged notes between the active store and its archive on the staged copy."""
    staged = source.copy()
    added = target.keys() - source.keys()
    archive = f"{ARCHIVE_DIR}/"
    for old in source.keys() - target.keys():
        topic = old.removeprefix(archive)
        if "/" in topic:
            continue
        new = f"{archive}{topic}" if old == topic else topic
        if new in added and source[old] == target[new]:
            destination = stage / new
            destination.parent.mkdir(parents=True, exist_ok=True)
            (stage / old).rename(destination)
            staged[new] = staged.pop(old)
    return staged


def _rewrite(stage: Path, source: Notes, target: Notes) -> None:
    for name in source.keys() - target.keys():
        (stage / name).unlink()
    for name, content in target.items():
        if source.get(name) != content:
            file = stage / name
            file.parent.mkdir(parents=True, exist_ok=True)
            if name in source:
                file.write_bytes(content)
            else:
                fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(content)
    if read_snapshot(str(stage)) != target:
        raise PublishConflict("staged files differ from the approved target")


def _install(live: Path, stage: Path, original: Path, captured: dict[str, FileState]) -> None:
    if _tree(live) != captured:
        raise PublishConflict("live directory changed while staging the approved update")
    live.rename(original)
    try:
        if _tree(original) != captured or os.path.lexists(live):
            raise PublishConflict(f"live directory changed during publication; original is at {original}")
        stage.rename(live)
    except BaseException:
        if not os.path.lexists(live):
            original.rename(live)
        raise


def _remove(transaction: Path) -> None:
    def retry(func: Any, path: str, exc: Any) -> None:
        parent = Path(path).parent  # a staged copy keeps a read-only directory's mode
        if parent.is_relative_to(transaction):
            with suppress(OSError):
                os.chmod(parent, stat.S_IMODE(os.lstat(parent).st_mode) | stat.S_IRWXU)
        if func not in (os.unlink, os.remove, os.rmdir):
            raise exc[1]
        with suppress(FileNotFoundError):
            mode = os.lstat(path).st_mode
            if not stat.S_ISLNK(mode):
                os.chmod(path, stat.S_IMODE(mode) | stat.S_IWRITE)
            func(path)

    shutil.rmtree(transaction, onerror=retry)


def publish(directory: str, source: Notes, target: Notes) -> bool:
    path = Path(directory)
    live = path.parent.resolve(strict=True) / path.name
    if not path.name or path.name == "..":
        raise InputError("choose a named memory directory")
    transaction = live.with_name(f".{live.name}.dokimi-dream")
    stage, original = transaction / "staged", transaction / "original"
    try:
        transaction.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise PublishConflict(f"another update or interrupted transaction is at {transaction}") from exc
    installed = False
    try:
        captured = _tree(live)
        current = read_snapshot(str(live))
        if current == target:
            return False
        if current != source:
            raise PublishConflict("live Markdown differs from the approved source snapshot")
        shutil.copytree(live, stage, symlinks=True)
        if _tree(stage) != captured:
            raise PublishConflict("staged copy could not preserve the live directory's files and ownership")
        _rewrite(stage, _relocate(stage, source, target), target)
        _install(live, stage, original, captured)
        installed = True
        return True
    finally:
        if installed or not os.path.lexists(original):
            try:
                _remove(transaction)
            except OSError as exc:
                if installed:
                    raise InputError(f"memory update installed but could not clean up {transaction}: {exc}") from exc
                raise
