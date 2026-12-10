# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Docker subprocess helpers for task harnesses."""
from __future__ import annotations

import posixpath
import shlex
import subprocess
from typing import Mapping, Optional

from dokimi import docker_cmd, process

from .container_agent import DOCKER_STEP_TIMEOUT, Docker
from .models import TaskBudgetTimeout
from .network_policy import redact as _redact
from .tasks import ContainerStep


def _describe_timeout(exc: subprocess.TimeoutExpired) -> str:
    """``TimeoutExpired`` for run.log: its ``str()`` holds the raw argv."""
    cmd = exc.cmd if isinstance(exc.cmd, (list, tuple)) else [str(exc.cmd)]
    return (f"after {exc.timeout}s: "
            + " ".join(shlex.quote(_redact(str(a))) for a in cmd))


def _timeout_reward(metrics: dict, exc: subprocess.TimeoutExpired, *, requires_verdict: bool) -> float | None:
    if isinstance(exc, TaskBudgetTimeout):
        metrics["task_budget_timeout"] = True
        return 0.0
    if requires_verdict:
        metrics["error"] = f"Docker step timed out: {_describe_timeout(exc)}"
        return None
    return 0.0


def _copy_into(step: ContainerStep, container: str, log, docker: Docker) -> None:
    """Copy a step's files in. A directory's contents go to its dest: ``docker cp src c:dest``
    nests ``src`` inside a dest the image already has (``RUN mkdir -p /tests/...``), so the
    entry script would be missing. Same as BenchFlow: ``mkdir -p``, then ``src/.``."""
    dirs = [d if src.is_dir() else posixpath.dirname(d) for src, d in step.copies]
    docker(["exec", "-u", "root", container, "mkdir", "-p", *dict.fromkeys(dirs)], log)
    for src, dest in step.copies:
        docker(["cp", f"{src}/." if src.is_dir() else str(src), f"{container}:{dest}"], log)


def _user(step: ContainerStep) -> list[str]:
    return ["-u", step.user] if step.user else []


def _docker(args: list[str], log, *, check: bool = True, timeout: Optional[float] = None,
            runner: process.Runner = process.run, env: Optional[Mapping[str, str]] = None) -> process.Completed:
    """Run a ``docker`` subcommand, tee-ing output (also a killed step's) to the run log.

    ``timeout`` is a step's own budget (build, solve, verify): running out raises
    :class:`TaskBudgetTimeout`, and the caller decides what the cell is.
    Any other step gets :data:`DOCKER_STEP_TIMEOUT`; running out is exit 124,
    which ``check`` raises like any failure (an errored cell). The CLI keeps the
    caller's environment: its context, ``DOCKER_HOST`` and ``~/.docker``. Its output
    is kept whole, in memory: callers parse it (the sidecar's decision log), and it is
    redacted before run.log gets all of it. ``env`` joins the CLI's environment (see ``exec_env_file``).
    """
    argv = docker_cmd.argv(*args)
    budget = timeout if timeout is not None else DOCKER_STEP_TIMEOUT
    proc = runner(argv, timeout=budget, env=process.Env.inherit(env), capture_limit=None)
    log.write(f"$ docker {' '.join(shlex.quote(_redact(a)) for a in args)}\n")
    # The output too: a verifier or a build step can echo a proxy URL it was given.
    if proc.stdout:
        log.write(_redact(proc.stdout))
    if proc.stderr:
        log.write(_redact(proc.stderr))
    if proc.timed_out:
        log.write(f"[killed after {budget:g}s]\n")
        if timeout is not None:
            raise TaskBudgetTimeout(argv, timeout, proc.stdout_bytes, proc.stderr_bytes)
    if check and proc.returncode != 0:
        why = f"timed out after {budget:g}s" if proc.timed_out else f"exit {proc.returncode}"
        raise RuntimeError(f"docker {args[0]} failed ({why}); see run.log")
    return proc
