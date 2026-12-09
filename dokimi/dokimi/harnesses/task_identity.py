# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Identify task inputs and receipt contents independently of the run directory."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from dokimi.digest import tree_digest
from dokimi.digest_entries import listed_entries
from dokimi.files import InputError

from .tasks import TaskSpec


def checksum(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, allow_nan=False, sort_keys=True).encode("ascii")).hexdigest()


def input_digest(path: Path, exclude: tuple[str, ...] = ()) -> str:
    if path.is_symlink() or any(p.is_symlink() for p in listed_entries(path)):
        raise InputError(f"resumable task inputs must be self-contained regular files: {path}")
    return tree_digest(path, strict=True, exclude=exclude, tracked={})


def task_inputs(task: TaskSpec) -> dict[str, Any]:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", task.docker_image or ""):
        raise InputError(f"{task.name}: --resume needs a pinned local sha256 Docker image ID")
    return {"image": task.docker_image, "task": input_digest(task.path, (task.tests_dir.name,)),
            "verifier": input_digest(task.tests_dir)}
