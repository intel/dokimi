# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Docker subprocess logging, timeouts and credential redaction for task harnesses."""
from __future__ import annotations

import shlex
import subprocess
from typing import Mapping, Optional

from dokimi import docker_cmd, process

from .container_agent import DOCKER_STEP_TIMEOUT
from .models import TaskBudgetTimeout
from .network_policy import redact as _redact


def _describe_timeout(exc: subprocess.TimeoutExpired) -> str:
    """``TimeoutExpired`` for run.log: its ``str()`` holds the raw argv."""
    cmd = exc.cmd if isinstance(exc.cmd, (list, tuple)) else [str(exc.cmd)]
    return (f"after {exc.timeout}s: "
            + " ".join(shlex.quote(_redact(str(a))) for a in cmd))


def _docker(args: list[str], log, *, check: bool = True, timeout: Optional[float] = None,
            runner: process.Runner = process.run, env: Optional[Mapping[str, str]] = None) -> process.Completed:
    """Run a ``docker`` subcommand, tee-ing output (also a killed step's) to the run log.

    ``timeout`` is a step's own budget (build, solve, verify): running out raises
    :class:`subprocess.TimeoutExpired`, and the caller decides what the cell is.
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
