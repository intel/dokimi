# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regrade a captured Harbor submission in a new task container."""
from __future__ import annotations

import shutil
import stat
import tempfile
from pathlib import Path

from dokimi import process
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
        if expected is None:
            if path.exists() or path.is_symlink():
                raise InputError(f"submission file is unexpectedly present: {path}")
            continue
        if path.is_symlink() or not path.is_file():
            raise InputError(f"submission is missing or not a regular file: {path}")
        shutil.copyfile(path, dest / name)
        (dest / name).chmod(modes[name] | stat.S_IRUSR)
        if file_sha(dest / name) != expected:
            raise InputError(f"submission digest mismatch: {path}")


def regrade(receipt: Path, task: TaskSpec, output: Path, *, runner: process.Runner = process.run) -> dict:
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
        mode = "null" if original["harness"] == "docker-null" else "regrade"
        harness = DockerSolverHarness("docker-regrade", mode=mode, replay_files=staged, replay_modes=data["modes"], runner=runner,
                                      network=(*original["network"], "solve=none"))
        result = harness.run(task, output_dir=output)
    return save_artifact("task_journal", {"kind": "regrade", "data": {
        "parent_receipt_sha256": file_sha(receipt), "parent_run_id": saved["run_id"], "identity": original,
        "verifier": inputs["verifier"], "verifier_changed": inputs["verifier"] != original["inputs"]["verifier"],
        "additional_model_calls": 0, "additional_model_usd": 0, "result": result.as_dict()}}, output / "regrade.json")


def recover_submission(receipt: Path, task: TaskSpec, identity: dict, attempt: Path, runner: process.Runner) -> dict:
    """Build a new matrix row from two immutable measurements, charging the original solve once."""
    original = load_artifact("task_journal", receipt)
    data = original["data"]
    if original["kind"] != "submission" or data["identity"] != identity:
        raise InputError(f"submission belongs to a different cell: {receipt}")
    if task_inputs(task) != identity["inputs"]:
        raise InputError(f"verifier or task changed during resume: {task.path}")
    evidence = regrade(receipt, task, attempt / "verification", runner=runner)["data"]
    if evidence["verifier_changed"]:
        raise InputError("verifier changed while recovering a matrix cell")
    row = evidence["result"].copy()
    metrics = dict(row["metrics"])
    metrics.update(data["solver_usage"])
    metrics.update(original_submission=str(receipt), regrade_receipt=str(attempt / "verification/regrade.json"),
                   solver_started=identity["harness"].startswith("docker-claude"))
    original_row = receipt.parent / "row.json"
    if original_row.exists():
        first = load_artifact("task_journal", original_row)["data"]["row"]
        row["elapsed_sec"] += first["elapsed_sec"]
        # Retain treatment, exploration, and solve telemetry alongside the new verifier's evidence.
        verifier_keys = {"error", "network", "null_check", "verifier_scores", "setup_error_code", "task_budget_timeout"}
        metrics.update({k: v for k, v in first["metrics"].items() if k not in verifier_keys})
        original_network = first["metrics"].get("network", {})
        metrics["network"] = {**metrics["network"], **{
            key: original_network[key] for key in ("solve", "solve_enforced", "skill") if key in original_network
        }}
        row["operations"] = first["operations"]
        row["command"] = first["command"]
    row.update(harness=identity["harness"], model=identity["model"], metrics=metrics, output_dir=str(receipt.parent))
    return row
