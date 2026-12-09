# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read the submitted mutation workspace and apply its test and build overlay to a clean copy."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath

from dokimi.digest_entries import children_matching, unlistable_message

from .container import ContainerError


def read_start_sha(run_dir: Path) -> str:
    path = run_dir / "meta.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContainerError(f"cannot read the mutation workspace's meta.json: {exc}") from exc
    start = meta.get("start_sha") if isinstance(meta, dict) else None
    if not isinstance(start, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", start):
        raise ContainerError("mutation workspace meta.json has no valid start_sha")
    return start


def default_patches(task_id: str, task_dir: Path) -> list[str]:
    """The task's ``mutants/*.patch``, task-relative and sorted. A ``mutants`` directory that cannot be listed is the
    task's error, not a task with no patch files; a missing one has none."""
    try:
        return [p.relative_to(task_dir).as_posix() for p in children_matching(task_dir / "mutants", "*.patch")]
    except OSError as exc:
        raise ContainerError(f"task {task_id}: {unlistable_message(task_dir / 'mutants', exc)}") from None


def overlay_authored(ws: Path, trial: Path, authored: list[str]) -> None:
    """Remove deleted paths before copying changed test/build files, including file/directory replacements."""
    added = []
    for rel in authored:
        src, dest = ws / rel, trial / rel
        if linked(trial, rel):
            raise ContainerError(f"symbolic link in the mutation start tree: {rel}")
        if src.is_file():
            added.append((src, dest))
        elif dest.is_file():
            dest.unlink()
    for src, dest in added:
        try:
            if dest.is_dir():
                # Only empty directories may disappear. Leave any unselected files intact.
                for directory, _, _ in os.walk(dest, topdown=False):
                    Path(directory).rmdir()
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ContainerError(f"authored path {dest.relative_to(trial)} conflicts with the starting library: {exc}") from exc
        shutil.copy2(src, dest)


def linked(ws: Path, rel: str) -> bool:
    """Whether ``rel``, or a directory above it in the tree, is a symbolic link: reading it would follow the link out."""
    path = ws
    for part in PurePosixPath(rel).parts:
        path = path / part
        if path.is_symlink():
            return True
    return False
