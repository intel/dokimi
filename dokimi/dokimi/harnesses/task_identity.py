# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Identify task inputs and receipt contents independently of the run directory."""
from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path
from typing import Any

from dokimi.digest import tree_digest, walk_entries
from dokimi.digest_entries import listed_entries
from dokimi.files import InputError

from .tasks import TaskSpec


def checksum(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, allow_nan=False, sort_keys=True).encode("ascii")).hexdigest()


def input_digest(path: Path, exclude: tuple[str, ...] = ()) -> str:
    if stat.S_ISDIR(_require_regular_input(path)):
        for entry in listed_entries(path):
            _require_regular_input(entry)
    return tree_digest(path, exclude=exclude, tracked={})


def _require_regular_input(path: Path) -> int:
    mode = path.lstat().st_mode
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise InputError(f"resumable task inputs must be self-contained regular files: {path}")
    return mode


def shared_task_digest(task: TaskSpec) -> str | None:
    """Identify the effective instruction, verifier and environment shared by two solutions."""
    try:
        context = task.build_context.resolve()
        dockerfile = (task.build_context / task.dockerfile).resolve()
    except (OSError, RuntimeError):
        return None
    if not context.is_relative_to(task.path) or not dockerfile.is_relative_to(task.path):
        return None
    # A legacy build context can contain the oracle file as a potential build input.
    excluded = tuple(sorted({path.relative_to(task.path).as_posix() for path, _ in task.oracle_step.copies
                             if not path.is_relative_to(context) and not dockerfile.is_relative_to(path)}))
    if any(not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
           for mode in (entry.lstat().st_mode for entry in walk_entries(task.path, excluded))):
        return None
    return checksum({'instruction': task.instruction, 'files': tree_digest(task.path, exclude=excluded, tracked={})})


def task_inputs(task: TaskSpec) -> dict[str, Any]:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", task.docker_image or ""):
        raise InputError(f"{task.name}: --resume needs a pinned local sha256 Docker image ID")
    return {"image": task.docker_image, "task": input_digest(task.path, (task.tests_dir.name,)),
            "verifier": input_digest(task.tests_dir)}
