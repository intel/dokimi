# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run a trusted verifier against a correct and a plausible-wrong control."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.tasks import TaskSpec, load_task
from dokimi.repos.arms import tree_sha256

from .checker import SYSTEM_ENV, check, session_env

TASK_SOURCES = ("real", "modified real", "synthetic")


def check_controls(tasks: list[TaskSpec], mode: str, *, runner: process.Runner = process.run) -> dict[str, Any]:
    rows = [_controls(task, mode, runner) for task in tasks]
    sources = {tag: sum(row["source"] == tag for row in rows) for tag in TASK_SOURCES}
    return {"mode": mode, "tasks": rows, "source_mix": sources, "mostly_synthetic": sources["synthetic"] > len(rows) / 2}


def _controls(task: TaskSpec, mode: str, runner: process.Runner) -> dict[str, Any]:
    row: dict[str, Any] = {"task": task.name, "source": task.metadata.get("source")}
    if row["source"] not in TASK_SOURCES:
        return {**row, "status": "FAIL", "reason": "missing or invalid metadata.source"}
    try:
        row["task_digest"] = tree_sha256(task.path)
        if mode == "host":
            good, wrong = (_host_control(task, name, runner) for name in ("good", "wrong"))
        else:
            good, wrong = _docker_controls(task, runner)
    except (OSError, RuntimeError, ValueError):
        good = wrong = "INCONCLUSIVE"
    if "MISSING" in (good, wrong) or good == "FAIL" or wrong == "PASS":
        status = "FAIL"
    elif "INCONCLUSIVE" in (good, wrong):
        status = "INCONCLUSIVE"
    else:
        status = "PASS"
    return {**row, "status": status, "good": good, "wrong": wrong}


def _host_control(task: TaskSpec, name: str, runner: process.Runner) -> str:
    source = task.path / "controls" / name
    if not source.is_dir():
        return "MISSING"
    with tempfile.TemporaryDirectory(prefix="dokimi-control-") as scratch:
        tmp = Path(scratch)
        home, workspace, venv = tmp / "home", tmp / "workspace", tmp / "venv"
        home.mkdir()
        shutil.copytree(source, workspace)
        env = process.Env.only(SYSTEM_ENV, session_env(home, venv))
        setup = runner([sys.executable, "-m", "venv", str(venv)], cwd=workspace, timeout=120, env=env)
        if not setup.ok:
            return "INCONCLUSIVE"
        trace = tmp / "transcript.jsonl"
        trace.write_text("", encoding="utf-8")
        return str(check(task, workspace, venv, home, trace, runner=runner)["verdict"])


def _docker_controls(task: TaskSpec, runner: process.Runner) -> tuple[str, str]:
    good = task.solution_dir / "solve.sh"
    wrong = task.path / "controls" / "wrong" / "solve.sh"
    if not good.is_file() or not wrong.is_file():
        return ("INCONCLUSIVE" if good.is_file() else "MISSING",
                "INCONCLUSIVE" if wrong.is_file() else "MISSING")
    if not shutil.which("docker"):
        return "INCONCLUSIVE", "INCONCLUSIVE"
    with tempfile.TemporaryDirectory(prefix="dokimi-control-") as scratch:
        tmp = Path(scratch)
        harness = create_harness("docker-oracle", runner=runner)
        positive = harness.run(task, output_dir=tmp / "good")
        alternate = tmp / "subject" / task.name
        shutil.copytree(task.path, alternate, symlinks=True)
        target = alternate / good.relative_to(task.path)
        if not target.parent.resolve().is_relative_to(alternate.resolve()):
            return _binary(positive.reward), "MISSING"
        if target.is_symlink():
            target.unlink()
        shutil.copyfile(wrong, target)
        negative = harness.run(load_task(alternate), output_dir=tmp / "wrong")
        return _binary(positive.reward), _binary(negative.reward)


def _binary(reward: float | None) -> str:
    return "INCONCLUSIVE" if reward is None else "PASS" if reward >= 1 else "FAIL"
