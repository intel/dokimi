# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run a trusted verifier against a correct and a plausible-wrong control."""

from __future__ import annotations

import math
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

from dokimi import process
from dokimi.digest import strip_extended_prefix, tree_digest
from dokimi.files import InputError
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.tasks import FORMAT_TBENCH_V1, TaskSpec, load_task

from .checker import SYSTEM_ENV, check, refuse_workspace_checker, session_env, venv_bin
from .container import assess_container

TASK_SOURCES = ("real", "modified real", "synthetic")


class _UnsafeControlLink(OSError):
    pass


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def task_control_digest(task: Path) -> str:
    """Hash task inputs and refuse links whose targets cannot be checked inside the task."""
    task = task.resolve(strict=True)
    for path in _control_links(task):
        _check_control_link(path, task)
    return tree_digest(task, strict=True, tracked={})


def _control_links(task: Path) -> Iterator[Path]:
    for directory, dirs, files in os.walk(task, onerror=_raise_walk_error):
        for name in (*dirs, *files):
            path = Path(directory) / name
            if path.is_symlink():
                yield path


def _control_link_target(path: Path) -> Path:
    target = path.readlink()
    return Path(strip_extended_prefix(os.fspath(target))) if os.name == "nt" else target


def _absolute_control_suffix(target: Path, task: Path) -> Path:
    if target.is_relative_to(task):
        return target.relative_to(task)
    # TaskSpec holds a resolved root. Find its alias before walking the suffix,
    # so a link that leaves the task after that prefix is still refused.
    for prefix in (*reversed(target.parents), target):
        if ".." in prefix.parts:
            break
        if prefix.resolve(strict=True) == task:
            return target.relative_to(prefix)
    raise ValueError("target has no task directory prefix")


def _check_control_link(path: Path, task: Path) -> None:
    try:
        target = _control_link_target(path)
        position = task if target.is_absolute() else path.parent
        parts = _absolute_control_suffix(target, task).parts if target.is_absolute() else target.parts
        for part in parts:
            position = (position / part).resolve(strict=True)
            if not position.is_relative_to(task):
                raise ValueError("target leaves the task directory")
    except (OSError, RuntimeError, ValueError) as exc:
        raise _UnsafeControlLink(f"cannot fingerprint task symbolic link: {path.relative_to(task)}") from exc


def refuse_control_output(path: Path, tasks: list[Path], option: str) -> None:
    """Keep the report and rejected sibling from changing any task fingerprint."""
    if not tasks:
        return
    destinations = (path, path.with_name(path.name + ".rejected"))
    try:
        resolved = {p.resolve() for p in destinations}
        # Sibling removal targets the link itself; writing can target the resolved path.
        locations = resolved | {p.parent.resolve() / p.name for p in destinations}
        touches_task = any(p.is_relative_to(task.resolve()) for task in tasks for p in locations)
        linked = any(p.is_file() and p.stat().st_nlink > 1 for p in resolved)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot resolve {option} {path}: {exc}") from exc
    if touches_task:
        raise InputError(f"{option} must be outside the task directories")
    if linked:
        raise InputError(f"{option} and its rejected sibling must not be hard-linked")


def source_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    sources = {tag: sum(row.get("source") == tag and row["status"] == "PASS" for row in rows)
               for tag in TASK_SOURCES}
    return {"source_mix": sources, "mostly_synthetic": 2 * sources["synthetic"] > sum(sources.values())}


def check_controls(tasks: list[TaskSpec], mode: str, *, runner: process.Runner = process.run) -> dict[str, Any]:
    rows = [_controls(task, mode, runner) for task in tasks]
    return {"mode": mode, "tasks": rows, **source_summary(rows)}


def _controls(task: TaskSpec, mode: str, runner: process.Runner) -> dict[str, Any]:
    source = task.metadata.get("source")
    if source not in TASK_SOURCES:
        return {"task": task.name, "source": None, "status": "FAIL", "reason": "missing or invalid metadata.source"}
    row: dict[str, Any] = {"task": task.name, "source": source}
    try:
        before = task_control_digest(task.path)
        run = _host_control if mode == "host" else _docker_control
        good, wrong = (run(task, name, runner) for name in ("good", "wrong"))
        if task_control_digest(task.path) != before:
            return {**row, "status": "INCONCLUSIVE", "reason": "task changed while running the controls"}
    except _UnsafeControlLink as exc:
        return {**row, "status": "INCONCLUSIVE", "reason": str(exc)}
    except (OSError, RuntimeError, ValueError):
        return {**row, "status": "INCONCLUSIVE", "reason": "controls could not read or prepare the task inputs"}
    if "MISSING" in (good, wrong) or good == "FAIL" or wrong == "PASS":
        status = "FAIL"
    elif "INCONCLUSIVE" in (good, wrong):
        status = "INCONCLUSIVE"
    else:
        status = "PASS"
    return {**row, "status": status, "good": good, "wrong": wrong, "task_digest": before}


def _host_control(task: TaskSpec, name: str, runner: process.Runner) -> str:
    source = task.path / "controls" / name
    if not source.is_dir():
        return "MISSING"
    try:
        refuse_workspace_checker(task)
        timeout = float(task.verifier.get("timeout_sec", 120))
        if not math.isfinite(timeout) or timeout <= 0:
            return "INCONCLUSIVE"
        return _host_fixture(task, source, runner, timeout=timeout)
    except (InputError, OSError, TypeError, ValueError):
        return "INCONCLUSIVE"


def _host_fixture(task: TaskSpec, source: Path, runner: process.Runner, *, timeout: float) -> str:
    with tempfile.TemporaryDirectory(prefix="dokimi-control-", ignore_cleanup_errors=True) as scratch:
        tmp = Path(scratch)
        home, agent_home = tmp / "checker-home", tmp / "agent-home"
        workspace, venv = tmp / "workspace", tmp / "venv"
        home.mkdir()
        agent_home.mkdir()
        shutil.copytree(source, workspace)
        agent_venv = workspace / ".dokimi-venv"
        if agent_venv.exists() or agent_venv.is_symlink():
            return "INCONCLUSIVE"
        for home_dir, environment in ((agent_home, agent_venv), (home, venv)):
            env = process.Env.only(SYSTEM_ENV, session_env(home_dir, environment))
            if not runner([sys.executable, "-m", "venv", str(environment)], cwd=workspace, timeout=120, env=env).ok:
                return "INCONCLUSIVE"
        setup = workspace / "control_setup.py"
        if setup.is_file():
            python = venv_bin(agent_venv) / ("python.exe" if os.name == "nt" else "python")
            env = process.Env.only(SYSTEM_ENV, session_env(agent_home, agent_venv))
            if not runner([str(python), str(setup)], cwd=workspace, timeout=timeout, env=env).ok:
                return "INCONCLUSIVE"
            setup.unlink(missing_ok=True)
        trace = tmp / "transcript.jsonl"
        fixture = workspace / trace.name
        if fixture.is_file():
            fixture.replace(trace)
        else:
            trace.touch()
        return str(check(task, workspace, venv, home, trace, runner=runner)["verdict"])


def _docker_control(task: TaskSpec, name: str, runner: process.Runner) -> str:
    oracle = task.path / "solution.sh" if task.format == FORMAT_TBENCH_V1 else task.solution_dir / "solve.sh"
    candidate = oracle if name == "good" else task.path / "controls" / "wrong" / "solve.sh"
    if not candidate.is_file():
        return "MISSING"
    if not shutil.which("docker"):
        return "INCONCLUSIVE"
    try:
        with tempfile.TemporaryDirectory(prefix="dokimi-control-", ignore_cleanup_errors=True) as scratch:
            tmp = Path(scratch)
            subject = task if name == "good" else _with_wrong_solution(task, oracle, candidate, tmp)
            out = tmp / "run"
            result = create_harness("docker-oracle", runner=runner).run(subject, output_dir=out)
            return str(assess_container(result, out)["verdict"])
    except (OSError, RuntimeError, ValueError):
        return "INCONCLUSIVE"


def _with_wrong_solution(task: TaskSpec, oracle: Path, candidate: Path, tmp: Path) -> TaskSpec:
    alternate = tmp.resolve(strict=True) / task.name
    _clone_control_task(task.path.resolve(strict=True), alternate)
    target = alternate / oracle.relative_to(task.path)
    if not target.parent.resolve().is_relative_to(alternate):
        raise ValueError("oracle directory points outside the task")
    if target.is_symlink():
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(candidate, target)
    return load_task(alternate)


def _clone_control_task(source: Path, alternate: Path) -> None:
    shutil.copytree(source, alternate, symlinks=True)
    links = list(_control_links(alternate))
    for link in links:
        target = _control_link_target(link)
        if target.is_absolute():
            rebased = alternate / _absolute_control_suffix(target, source)
            directory = (source / link.relative_to(alternate)).is_dir()
            _replace_control_link(link, rebased, directory=directory)
    # Check once the whole chain points into the clone, including mixed absolute and relative links.
    for link in links:
        _check_control_link(link, alternate)


def _replace_control_link(link: Path, target: Path, *, directory: bool) -> None:
    # copytree preserves permissions, including those of read-only fixture directories.
    parent = link.parent
    mode = stat.S_IMODE(parent.stat().st_mode)
    make_writable = not mode & stat.S_IWUSR
    if make_writable:
        parent.chmod(mode | stat.S_IWUSR)
    try:
        link.unlink()
        link.symlink_to(target, target_is_directory=directory)
    finally:
        if make_writable:
            parent.chmod(mode)
