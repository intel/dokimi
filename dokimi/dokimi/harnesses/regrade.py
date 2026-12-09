# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regrade a captured Harbor submission in a new task container."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from dokimi.artifacts import load_artifact, save_artifact
from dokimi.files import InputError

from .docker_solver import DockerSolverHarness
from .submission import declared_files, file_sha
from .task_identity import checksum, task_inputs
from .tasks import TaskSpec


def _stage(source: Path, dest: Path, files: dict[str, str | None], modes: dict[str, int]) -> None:
    if source.is_symlink() or not source.is_dir():
        raise InputError(f"missing submission directory: {source}")
    for name, expected in files.items():
        path = source / name
        if expected is None and not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or not path.is_file():
            raise InputError(f"submission is missing or not a regular file: {path}")
        shutil.copyfile(path, dest / name)
        (dest / name).chmod(modes[name])
        if file_sha(dest / name) != expected:
            raise InputError(f"submission digest mismatch: {path}")


def regrade(receipt: Path, task: TaskSpec, output: Path) -> dict:
    saved = load_artifact("task_journal", receipt)
    if saved["kind"] != "submission":
        raise InputError("expected a saved submission receipt")
    data = saved["data"]
    original = data["identity"]
    inputs = task_inputs(task)
    if task.name != original["task"] or inputs["task"] != original["inputs"]["task"]:
        raise InputError("task identity differs from the captured submission")
    if inputs["image"] != original["inputs"]["image"] or set(declared_files(task)) != set(data["files"]):
        raise InputError("image or submission declaration differs from the captured submission")
    if checksum({k: v for k, v in data.items() if k != "sha256"}) != data["sha256"]:
        raise InputError("submission receipt digest mismatch")
    with tempfile.TemporaryDirectory(prefix="dokimi-regrade-") as tmp:
        staged = Path(tmp)
        _stage(receipt.parent / "submission", staged, data["files"], data["modes"])
        output.mkdir(parents=True)
        harness = DockerSolverHarness("docker-regrade", mode="regrade", replay_files=staged,
                                      network=(*original["network"], "solve=none"))
        result = harness.run(task, output_dir=output)
    return save_artifact("task_journal", {"kind": "regrade", "data": {
        "parent_receipt_sha256": file_sha(receipt), "parent_run_id": saved["run_id"], "identity": original,
        "verifier": inputs["verifier"], "verifier_changed": inputs["verifier"] != original["inputs"]["verifier"],
        "additional_model_calls": 0, "additional_model_usd": 0, "result": result.as_dict()}}, output / "regrade.json")
