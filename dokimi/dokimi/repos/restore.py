# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Hidden files staged into a run's workspace for a grade, and taken back out after it."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath


@contextlib.contextmanager
def restored(workspace: Path, rels: list[str], stage: Callable[[], str | None]) -> Iterator[str | None]:
    """Run ``stage`` (which copies the hidden files ``rels`` into ``workspace``) and yield what it returns, then put
    the workspace back as the agent left it: the agent's own copy of each path returns, and a file or directory
    the staging made is removed. A link on the way to a path is never followed."""
    saved: dict[str, Path] = {}  # rel -> where the agent's own copy waits while the grade runs
    made: list[Path] = []  # the directories on the way that the staging creates
    with tempfile.TemporaryDirectory(prefix="dokimi-hidden-") as tmp:
        try:
            _set_aside(workspace, rels, Path(tmp), saved, made)
        except BaseException:
            _put_back(workspace, [], saved, made)  # nothing was staged yet: only the moved copies go back
            raise
        try:
            yield stage()
        finally:
            _put_back(workspace, rels, saved, made)


def _set_aside(workspace: Path, rels: list[str], tmp: Path, saved: dict[str, Path], made: list[Path]) -> None:
    for i, rel in enumerate(rels):
        made += [workspace / p for p in reversed(PurePosixPath(rel).parents[:-1])
                 if not os.path.lexists(workspace / p) and workspace / p not in made]
        dest = workspace / rel
        if _reached_by_real_dirs(workspace, rel) and (dest.is_symlink() or dest.is_file()):
            kept = tmp / str(i)
            shutil.move(str(dest), str(kept))  # a copy that fails leaves the agent's file where it was
            saved[rel] = kept  # recorded only once the move is done, so a partial copy is never put back


def _put_back(workspace: Path, staged: list[str], saved: dict[str, Path], made: list[Path]) -> None:
    for rel in reversed(staged):  # the staged copy, or a link the agent left, goes: a regrade must not see it
        dest = workspace / rel
        if _reached_by_real_dirs(workspace, rel) and (dest.is_symlink() or dest.is_file()):
            dest.unlink()
    for rel, kept in saved.items():
        shutil.move(str(kept), str(workspace / rel))
    for d in reversed(made):
        with contextlib.suppress(OSError):  # not empty: files of the agent's keep it
            d.rmdir()


def _reached_by_real_dirs(workspace: Path, rel: str) -> bool:
    """Whether ``workspace/rel`` is reached through real directories only: a link on the way is never followed."""
    return not any((workspace / p).is_symlink() for p in reversed(PurePosixPath(rel).parents[:-1]))
