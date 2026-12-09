# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Capture the task author's declared file submission before verification."""

from __future__ import annotations

import hashlib
import re
import stat
from pathlib import Path
from typing import Any

from dokimi.artifacts import save_artifact
from dokimi.docker_cmd import Docker
from dokimi.files import InputError

from .tasks import TaskSpec


def declared_files(task: TaskSpec) -> list[str]:
    names = task.verifier.get("submission_files", [])
    if not isinstance(names, list) or not all(
        isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", n) for n in names
    ):
        raise InputError(f"{task.name}: submission_files must list plain filenames relative to /app")
    if len(names) != len(set(names)):
        raise InputError(f"{task.name}: duplicate submission filename")
    if names and (task.format != "harbor" or task.environment.get("workdir") != "/app"):
        raise InputError(f"{task.name}: file regrading requires a Harbor task with workdir /app")
    return names


def file_sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise InputError(f"expected a regular submission file: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def capture_submission(task: TaskSpec, container: str, attempt: Path, identity: dict,
                       docker: Docker, log: Any, usage: dict[str, Any]) -> None:
    names = declared_files(task)
    if not names:
        return
    directory = attempt / "submission"
    directory.mkdir()
    hashes: dict[str, str | None] = {}
    modes: dict[str, int] = {}
    for name in names:
        source = f"/app/{name}"
        # Only a confirmed absence counts as a no-file submission; a failed Docker transport must surface.
        exists = docker(["exec", container, "sh", "-c",
                         'test ! -L "$1" && { test -f "$1" || { test ! -e "$1" && exit 42; }; }',
                         "sh", source], log, check=False)
        if exists.returncode == 42:
            hashes[name] = None
            continue
        if exists.returncode:
            raise InputError(f"cannot capture regular file {source}; see run.log")
        dest = directory / name
        docker(["cp", f"{container}:{source}", str(dest)], log)
        hashes[name] = file_sha(dest)
        modes[name] = stat.S_IMODE(dest.stat().st_mode) & 0o777
    from .task_identity import checksum

    data = {"identity": identity, "files": hashes, "modes": modes, "solver_usage": usage}
    save_artifact("task_journal", {"kind": "submission", "data": {**data, "sha256": checksum(data)}},
                  attempt / "submission.json")
