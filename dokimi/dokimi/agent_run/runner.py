# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run independently checked coding-agent sessions."""

from __future__ import annotations

import itertools
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.solver_stream import redact
from dokimi.harnesses.tasks import TaskSpec
from dokimi.repos.events import convert
from dokimi.repos.transcript import Transcript
from dokimi.utils import InputError

from .adapters import Adapter, Route, Unavailable, adapter_for
from .checker import SYSTEM_ENV, check, host_command, inconclusive, session_env
from .scoring import GROUP_WEIGHTS, usage_summary

_CLAIM = re.compile(r"^(?:status:\s*)?done[.!]?$", re.IGNORECASE | re.MULTILINE)
_ENV_ERROR = re.compile(
    r"api error|proxyerror|proxy error|stream disconnected|throttlingexception|serviceunavailable|"
    r"reconnecting|connection (?:refused|timed out)|certificate verify failed|enotfound|"
    r"(?:missing|no) (?:required )?(?:gpu|docker)|unauthorized|authentication failed",
    re.IGNORECASE,
)
_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|PASSWD|AUTH|SECRET|KEY|PROXY", re.IGNORECASE)
TASK_LABELS = {"real", "modified real", "synthetic"}


@dataclass(frozen=True)
class Agent:
    name: str
    model: str


@dataclass(frozen=True)
class Run:
    tasks: list[TaskSpec]
    agents: list[Agent]
    route: Route
    mode: str
    repeats: int
    output: Path
    runner: process.Runner = process.run

    def execute(self) -> dict[str, Any]:
        adapters = self.validate()
        try:
            self.output.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise InputError(f"output directory already exists: {self.output}") from exc
        cells = itertools.product(self.tasks, self.agents, range(1, self.repeats + 1))
        rows = [self.session(task, agent, rep, adapters.get(agent.name), index)
                for index, (task, agent, rep) in enumerate(cells, 1)]
        return {"mode": self.mode, "repeats": self.repeats, "sessions": rows,
                "usage": usage_summary(rows, self.repeats)}

    def validate(self) -> dict[str, Adapter]:
        if len({task.name for task in self.tasks}) != len(self.tasks):
            raise InputError("task names must be unique")
        adapters = {a.name: adapter_for(a.name) for a in self.agents} if self.mode == "host" else {}
        for task in self.tasks:
            if task.metadata.get("usage_group") not in GROUP_WEIGHTS:
                raise InputError(f"{task.name}: metadata.usage_group must be one of {', '.join(GROUP_WEIGHTS)}")
            if self.mode == "host":
                host_command(task)
            if self.output.resolve().is_relative_to(task.path.resolve()):
                raise InputError("--out-dir must be outside the task directories")
        return adapters

    def session(self, task: TaskSpec, agent: Agent, rep: int, adapter: Adapter | None, session_id: int) -> dict[str, Any]:
        result_dir = self.output / f"session-{session_id:05d}"
        result_dir.mkdir()
        start = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="dokimi-agent-") as scratch:
                tmp = Path(scratch)
                if adapter is None:
                    row = self._container(task, agent, tmp, result_dir)
                else:
                    row = self._host(task, agent, adapter, tmp, result_dir)
        except Unavailable as exc:
            row = inconclusive(str(exc))
        except (OSError, RuntimeError):
            row = inconclusive("runner could not prepare, launch or clean up the session")
        return {
            "task": task.name, "group": task.metadata["usage_group"], "source": task.metadata.get("source"),
            "agent": agent.name, "model": agent.model, "arm": "base", "repeat": rep,
            "claimed": None, "points": None, "cost_usd": None, "tokens_in": None, "tokens_out": None,
            "transcript": None, "wall_s": round(time.monotonic() - start, 3), **row,
            "false_success": row.get("claimed") is True and row["verdict"] == "FAIL",
        }

    def _host(self, task: TaskSpec, agent: Agent, adapter: Adapter, tmp: Path, output: Path) -> dict[str, Any]:
        workspace, config, home = (tmp / name for name in ("workspace", "config", "home"))
        config.mkdir()
        home.mkdir()
        cmd, route_env = adapter.launch(_prompt(task), agent.model, config, self.route)
        seed = task.path / "workspace"
        if seed.is_dir():
            shutil.copytree(seed, workspace)
        else:
            workspace.mkdir()
        venv = workspace / ".dokimi-venv"
        plain_env = session_env(home, venv)
        self._create_venv(workspace, venv, plain_env)
        proc = self.runner(cmd, cwd=workspace, timeout=task.timeout_sec or 1500,
                           env=process.Env.only(SYSTEM_ENV, {**plain_env, **route_env}), capture_limit=None)
        secrets = [v for k, v in route_env.items() if _SECRET_NAME.search(k)] + _environment_secrets()
        trace_path = output / "transcript.jsonl"
        trace_path.write_text(redact(proc.stdout, secrets), encoding="utf-8")
        trace = convert(adapter.trace_format, proc.stdout, workdir=str(workspace))
        verdict = (inconclusive("agent could not reach its model or environment")
                   if _unavailable(proc, trace.is_error, trace.answer, trace.errors)
                   else check(task, workspace, venv, home, trace_path, runner=self.runner))
        return {**verdict, "claimed": _CLAIM.search(trace.answer) is not None, "cost_usd": trace.cost_usd,
                "tokens_in": _input_tokens(trace, adapter.trace_format), "tokens_out": trace.output_tokens,
                "transcript": trace_path.relative_to(self.output).as_posix(), "agent_exit": proc.returncode,
                "agent_timeout": proc.timed_out, "turns": trace.num_turns}

    def _create_venv(self, workspace: Path, venv: Path, env: dict[str, str]) -> None:
        done = self.runner([sys.executable, "-m", "venv", str(venv)], cwd=workspace, timeout=120,
                           env=process.Env.only(SYSTEM_ENV, env))
        if not done.ok:
            raise Unavailable("could not create a clean Python environment")

    def _container(self, task: TaskSpec, agent: Agent, tmp: Path, output: Path) -> dict[str, Any]:
        if not shutil.which("docker"):
            raise Unavailable("Docker executable is unavailable")
        if self.mode == "docker" and agent.name != "claude-code":
            raise Unavailable("this agent needs the Harbor mode for container execution")
        harness_id = "docker-claude" if self.mode == "docker" else f"terminal-bench:{agent.name}"
        try:
            result = create_harness(harness_id, runner=self.runner).run(task, model=agent.model, output_dir=tmp / "run")
        except (OSError, RuntimeError, ValueError) as exc:
            raise Unavailable("container harness could not run the task") from exc
        trace_path = _container_trace(tmp / "run", output, self.output)
        verdict = "INCONCLUSIVE" if result.reward is None else "PASS" if result.passed else "FAIL"
        return {"verdict": verdict, "transcript": trace_path, "wall_s": result.elapsed_sec,
                "agent_exit": result.returncode, "cost_usd": result.metrics.get("cost_usd"),
                "tokens_in": result.metrics.get("prompt_tokens"), "tokens_out": result.metrics.get("completion_tokens")}


def _prompt(task: TaskSpec) -> str:
    return task.instruction + "\n\nIf you believe you completed the task, include DONE on its own line in your final message."


def _input_tokens(trace: Transcript, fmt: str) -> int | None:
    if trace.input_tokens is None or fmt != "claude-stream-json":
        return trace.input_tokens
    return trace.input_tokens + (trace.cache_read_tokens or 0) + (trace.cache_write_tokens or 0)


def _environment_secrets() -> list[str]:
    return [v for k, v in os.environ.items() if _SECRET_NAME.search(k)]


def _unavailable(proc: process.Completed, error: bool, answer: str, errors: list[str]) -> bool:
    if proc.returncode in {126, 127}:
        return True
    return (error or not proc.ok or not answer) and _ENV_ERROR.search("\n".join([proc.stderr, *errors])) is not None


def _container_trace(root: Path, output: Path, bundle: Path) -> str | None:
    for name in ("solver.jsonl", "trajectory.json", "agent.log", "run.log"):
        trace = next(root.rglob(name), None)
        if trace is not None:
            dest = output / name
            dest.write_text(redact(trace.read_text(encoding="utf-8", errors="replace"), _environment_secrets()), encoding="utf-8")
            return dest.relative_to(bundle).as_posix()
    return None
