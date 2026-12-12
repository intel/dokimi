# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Durable receipts for an explicitly resumable Docker task matrix."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import process
from dokimi.artifacts import envelope, load_artifact, save_artifact
from dokimi.digest_entries import children_matching
from dokimi.files import InputError
from dokimi.measure import as_float

from .agent_sandbox import operator_source_env
from .task_identity import checksum, input_digest, task_inputs

if TYPE_CHECKING:
    from .runner import TaskSuiteRunner
    from .tasks import TaskSpec


def _skills(runner: TaskSuiteRunner) -> dict[str, str | None]:
    from .docker_solver import DockerSolverHarness

    skills = {}
    for name in runner.harnesses:
        harness = runner._create(name)
        if not isinstance(harness, DockerSolverHarness) or harness.mode == "probe":
            raise InputError("--resume supports docker-claude, docker-oracle and docker-null cells")
        skill = harness._resolve_skill_dir()
        if skill and runner.output_root.resolve().is_relative_to(skill.resolve()):
            raise InputError("resumable output must be outside its skill directory")
        skills[name] = input_digest(skill) if skill else None
    return skills


def _differing(saved: dict[str, Any], plan: dict[str, Any]) -> str:
    if saved["kind"] != "plan":
        return "kind"
    old = saved["data"]
    return ", ".join(sorted(k for k in old.keys() | plan.keys() if old.get(k) != plan.get(k)))


@dataclass
class TaskJournal:
    root: Path
    plan: dict[str, Any]

    @classmethod
    def open(cls, runner: TaskSuiteRunner) -> TaskJournal:
        from .submission import declared_files

        if runner.dry_run:
            raise InputError("--resume needs an executed task matrix")
        for t in runner.tasks:
            if runner.output_root.resolve().is_relative_to(t.path.resolve()):
                raise InputError("resumable output must be outside the task inputs")
            declared_files(t)
        stamp = envelope("task_journal")
        environ = operator_source_env()
        routing = {name: environ[name] for name in (
            "AWS_REGION", "AWS_DEFAULT_REGION", "ANTHROPIC_MODEL", "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
        ) if name in environ}
        plan = {"version": stamp["dokimi_version"], "commit": stamp["dokimi_commit"], "routing": routing,
                "tasks": {t.name: task_inputs(t) for t in runner.tasks}, "harnesses": _skills(runner),
                "model": runner.model, "network": list(runner.network), "repeats": runner.repeats,
                "baseline_harness": runner.baseline_harness}
        root = runner.output_root / "journal"
        path = root / "plan.json"
        if path.exists():
            saved = load_artifact("task_journal", path)
            if saved["kind"] != "plan" or saved["data"] != plan:
                raise InputError(f"resume identity differs from {path} in: {_differing(saved, plan)}; "
                                 "choose a fresh output directory")
        else:
            if children_matching(root, "*"):
                raise InputError(f"journal has cells but no plan: {root}")
            save_artifact("task_journal", {"kind": "plan", "data": plan}, path)
        return cls(root, plan)

    def identity(self, task: str, harness: str, repeat: int) -> dict[str, Any]:
        return {"task": task, "harness": harness, "repeat": repeat, "model": self.plan["model"],
                "skill": self.plan["harnesses"][harness], "inputs": self.plan["tasks"][task],
                "network": self.plan["network"]}

    def cell(self, identity: dict[str, Any]) -> Path:
        return self.root / checksum(identity)

    def completed(self, task: str, harness: str, repeat: int) -> dict | None:
        identity = self.identity(task, harness, repeat)
        directory = self.cell(identity)
        for attempt in children_matching(directory, "attempt-*"):
            path = attempt / "row.json"
            if not path.exists():
                continue
            receipt = load_artifact("task_journal", path)
            if receipt["kind"] != "attempt":
                raise InputError(f"expected an attempt receipt: {path}")
            data = receipt["data"]
            row = data["row"]
            if data["identity"] != identity or data["row_sha256"] != checksum(row):
                raise InputError(f"corrupt cell receipt: {path}")
            if reusable(row):
                return row
        return None

    def recover(self, task: TaskSpec, identity: dict, attempt: Path, runner: process.Runner) -> dict | None:
        """Retry verification only when a previous attempt already captured the solve."""
        from .regrade import recover_submission

        for previous in children_matching(self.cell(identity), "attempt-*"):
            receipt = previous / "submission.json"
            if receipt.is_file():
                return recover_submission(receipt, task, identity, attempt, runner)
        return None

    def start(self, identity: dict) -> Path:
        directory = self.cell(identity)
        directory.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="attempt-", dir=directory))

    def record(self, attempt: Path, identity: dict, row: dict) -> None:
        save_artifact("task_journal", {"kind": "attempt", "data": {
            "identity": identity, "row": row, "row_sha256": checksum(row)}}, attempt / "row.json")


def reusable(row: dict) -> bool:
    reward = as_float(row["reward"], bound=1)
    metrics = row["metrics"]
    completed = row["returncode"] == 0 or (
        row["returncode"] == 124 and reward == 0 and metrics.get("task_budget_timeout") is True
    )
    return (completed and reward is not None and reward >= 0
            and not any(metrics.get(k) for k in ("error", "solver_error", "recompile_failed")))
