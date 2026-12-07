# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Hidden files staged into a run's workspace for a grade, and taken back out after it."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath


@contextlib.contextmanager
def restored(workspace: Path, rels: list[str]) -> Iterator[list[str]]:
    """Set aside the agent's copies of ``rels`` and yield the list where the caller records staged paths.

    On exit, clear the staged paths and put the originals back without following parent links. Keep any original
    that could not be restored in its backup directory and report its location.
    """
    saved: dict[str, Path] = {}  # rel -> where the agent's own copy waits while the grade runs
    made: list[Path] = []  # the directories on the way that the staging creates
    staged: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="dokimi-hidden-"))
    try:
        _set_aside(workspace, rels, tmp, saved, made)
        yield staged
    finally:
        try:
            errors = _put_back(workspace, staged, saved, made)
        finally:
            retained = any(os.path.lexists(p) for p in saved.values())
            if not retained:
                shutil.rmtree(tmp)
        if errors:
            backup = f" (saved originals under {tmp})" if retained else ""
            raise OSError(f"cannot restore hidden files{backup}:\n" + "\n".join(errors))


def _set_aside(workspace: Path, rels: list[str], tmp: Path, saved: dict[str, Path], made: list[Path]) -> None:
    for rel in rels:
        made += [workspace / p for p in reversed(PurePosixPath(rel).parents[:-1])
                 if not os.path.lexists(workspace / p) and workspace / p not in made]
        dest = workspace / rel
        if all(not d.is_symlink() and d.is_dir() for d in _parents(workspace, rel)) and (
                dest.is_symlink() or dest.is_file()):
            kept = tmp / rel
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(kept))  # a copy that fails leaves the agent's file where it was
            saved[rel] = kept  # recorded only once the move is done, so a partial copy is never put back


def _put_back(workspace: Path, staged: list[str], saved: dict[str, Path], made: list[Path]) -> list[str]:
    errors = []
    for rel in dict.fromkeys((*reversed(staged), *saved)):
        dest = workspace / rel
        kept = saved.get(rel)
        try:
            if not _prepare_parents(workspace, rel, create=kept is not None):
                continue
            if not dest.is_symlink() and dest.is_dir():
                shutil.rmtree(dest)
            else:
                dest.unlink(missing_ok=True)
            if kept is not None:
                shutil.move(str(kept), str(dest))
        except OSError as exc:
            errors.append(f"{rel}: {exc}")
    for d in reversed(made):
        with contextlib.suppress(OSError):  # not empty: files of the agent's keep it
            if _prepare_parents(workspace, d.relative_to(workspace).as_posix(), create=False):
                d.rmdir()
    return errors


def _parents(workspace: Path, rel: str) -> Iterator[Path]:
    yield workspace
    yield from (workspace / p for p in reversed(PurePosixPath(rel).parents[:-1]))


def _prepare_parents(workspace: Path, rel: str, *, create: bool) -> bool:
    """Check directories from the workspace down and recreate missing ones only to restore an original."""
    for d in _parents(workspace, rel):
        if d.is_symlink():
            raise NotADirectoryError(f"{d} is a symbolic link")
        if d.is_dir():
            continue
        if d.exists():
            raise NotADirectoryError(f"{d} is not a directory")
        if not create:
            return False
        d.mkdir()
    return True
