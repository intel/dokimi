# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run independently checked coding-agent sessions."""

from __future__ import annotations

import itertools
import math
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.atomic_write import write_json_atomic
from dokimi.files import InputError
from dokimi.harnesses.command import MAX_TIMEOUT_SEC
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.solver_stream import redact
from dokimi.harnesses.tasks import TaskSpec
from dokimi.repos.events import convert
from dokimi.repos.transcript import Transcript

from .adapters import Adapter, ClaudeCode, Codex, Route, Unavailable, adapter_for
from .checker import SYSTEM_ENV, check, inconclusive, refuse_workspace_checker, session_env
from .container import claim, container_evidence, model_activity
from .controls import check_controls, task_control_digest
from .diagnostics import unavailable_reason
from .helpers import Helper, helper_effects
from .host_process import UsageProcess
from .scoring import GROUP_WEIGHTS, usage_summary
from .variants import variant_effects

_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|PASSWD|AUTH|SECRET|KEY|PROXY", re.IGNORECASE)
_NAMESPACE_ERROR = re.compile(r"(?m)^bwrap: (?:Creating new namespace failed|No permissions to create a new namespace)")
_HOST_CAPTURE_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class Agent:
    name: str
    model: str


SessionCell = tuple[str, Agent, int, str]
#: Asked before each session with the finished ones: ``(reason, message)`` stops the run, ``None`` goes on.
SessionStop = Callable[[list[dict[str, Any]]], tuple[str, str] | None]


@dataclass(frozen=True)
class Run:
    tasks: list[TaskSpec]
    agents: list[Agent]
    route: Route
    mode: str
    repeats: int
    output: Path
    runner: process.Runner = process.run
    helpers: tuple[Helper, ...] | None = None
    before_session: SessionStop | None = None
    #: ``(treated, reference)`` helper names: the edited skill and its original, run on the same cells.
    compare: tuple[tuple[str, str], ...] = ()

    def arm_names(self) -> list[str]:
        """The arms of a run: ``base`` and one per helper."""
        return ["base", *(helper.name for helper in self.helpers or ())]

    def planned(self) -> tuple[SessionCell, ...]:
        """The sessions a run would make, in order: tasks x agents x repeats x arms."""
        return self._cells([task.name for task in self.tasks], self.arm_names())

    def _cells(self, tasks: Iterable[str], arms: Iterable[str]) -> tuple[SessionCell, ...]:
        return tuple(itertools.product(tasks, self.agents, range(1, self.repeats + 1), arms))

    def execute(self, *, cells: tuple[SessionCell, ...] | None = None) -> dict[str, Any]:
        if not self.helpers:
            _check_compare(self.compare, set())
            return self._execute((), cells)
        with tempfile.TemporaryDirectory(prefix="dokimi-helpers-", ignore_cleanup_errors=True) as snapshot:
            return self._execute(self._prepare_helpers(Path(snapshot)), cells)

    def _execute(self, helpers: tuple[Helper, ...], selected: tuple[SessionCell, ...] | None) -> dict[str, Any]:
        adapters = self._validate(helpers)
        tasks = {task.name: task for task in self.tasks}
        arms: dict[str, Helper | None] = {"base": None, **{helper.name: helper for helper in helpers}}
        if selected is not None and (not selected or len(set(selected)) != len(selected) or any(
            task not in tasks or agent not in self.agents or not 1 <= rep <= self.repeats or arm not in arms
            for task, agent, rep, arm in selected
        )):
            raise InputError("selected sessions must be distinct cells in the run plan")
        cells = selected if selected is not None else self._cells(tasks, arms)
        try:
            self.output.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise InputError(f"output directory already exists: {self.output}") from exc
        controls = check_controls(self.tasks, "host" if self.mode == "host" else "docker", runner=self.runner)
        control_rows = {row["task"]: row for row in controls["tasks"]}
        rows: list[dict[str, Any]] = []
        stop = None
        for index, (task, agent, rep, arm) in enumerate(cells, 1):
            stop = self.before_session(rows) if self.before_session is not None else None
            if stop is not None:
                break
            rows.append(self.session(tasks[task], agent, rep, adapters.get(agent.name), index, control_rows[task], arms[arm]))
        # A run a cap stopped has no usage or helper verdict: a part of the cells is no measurement.
        whole = selected is None and stop is None
        result = {"mode": self.mode, "repeats": self.repeats, "sessions": rows,
                  "usage": usage_summary(rows, self.repeats) if whole else [], "controls": controls}
        if stop is not None:
            result["partial"] = {"reason": stop[0], "message": stop[1], "sessions_done": len(rows),
                                 "sessions_planned": len(cells)}
        if self.helpers is not None and whole:
            result["helpers"] = helper_effects(rows, helpers, self.repeats)
        if self.compare and whole:
            result["variants"] = variant_effects(rows, self.compare, self.repeats)
        return result

    def validate(self) -> dict[str, Adapter]:
        return self._validate(self._prepare_helpers())

    def _validate(self, helpers: tuple[Helper, ...]) -> dict[str, Adapter]:
        if len({task.name for task in self.tasks}) != len(self.tasks):
            raise InputError("task names must be unique")
        if self.mode == "docker" and any(agent.name != "claude-code" for agent in self.agents):
            raise InputError("--mode docker supports only claude-code; use --mode harbor for other container agents")
        adapters = {a.name: adapter_for(a.name) for a in self.agents} if self.mode == "host" else {}
        for task in self.tasks:
            self._validate_task(task)
        for name, adapter in adapters.items():
            if isinstance(adapter, (ClaudeCode, Codex)) and any(name in helper.configs for helper in helpers):
                try:
                    route_env = adapter.route_env(self.route)
                except Unavailable:
                    continue  # The host session records an unavailable route.
                for helper in helpers:
                    helper.check_env_overrides(name, route_env, os.environ, "the model route")
        return adapters

    def _prepare_helpers(self, snapshot: Path | None = None) -> tuple[Helper, ...]:
        if self.helpers and self.mode != "host":
            raise InputError("--helper needs --mode host")
        helpers = self.helpers or ()
        names = {helper.name for helper in helpers}
        if "base" in names or len(names) != len(helpers):
            raise InputError("helper names must be unique and cannot use the reserved name base")
        _check_compare(self.compare, names)
        return tuple(helper.validate(snapshot / str(i) if snapshot is not None else None)
                     for i, helper in enumerate(helpers))

    def _validate_task(self, task: TaskSpec) -> None:
        group = task.metadata.get("usage_group")
        if not isinstance(group, str) or group not in GROUP_WEIGHTS:
            raise InputError(f"{task.name}: metadata.usage_group must be one of {', '.join(GROUP_WEIGHTS)}")
        component = task.metadata.get("component")
        if component is not None and not isinstance(component, str):
            raise InputError(f"{task.name}: metadata.component must be a string")
        if self.output.resolve().is_relative_to(task.path.resolve()):
            raise InputError("--out-dir must be outside the task directories")
        if self.mode == "host":
            refuse_workspace_checker(task)
            UsageProcess.load(task.name, task.verifier)
        try:
            timeouts = (task.timeout_sec, float(task.verifier.get("timeout_sec", 120)))
        except (TypeError, ValueError, OverflowError):
            raise InputError(f"{task.name}: timeouts must be positive finite numbers") from None
        if any(t is not None and (not math.isfinite(t) or t <= 0) for t in timeouts):
            raise InputError(f"{task.name}: timeouts must be positive finite numbers")

    def session(self, task: TaskSpec, agent: Agent, rep: int, adapter: Adapter | None, session_id: int,
                control: dict[str, Any], helper: Helper | None = None) -> dict[str, Any]:
        result_dir = self.output / f"session-{session_id:05d}"
        result_dir.mkdir()
        start = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="dokimi-agent-", ignore_cleanup_errors=True) as scratch:
                tmp = Path(scratch)
                if control["status"] != "PASS":
                    row = inconclusive(_control_failure_reason(control))
                elif task_control_digest(task.path) != control["task_digest"]:
                    row = inconclusive("task files changed after checker controls")
                elif helper is not None and not helper.applies_to(agent.name):
                    row = inconclusive("helper has no configuration for this agent")
                elif adapter is None:
                    row = self._container(task, agent, tmp, result_dir)
                else:
                    row = self._host(task, agent, adapter, tmp, result_dir, control["task_digest"], helper)
        except Unavailable as exc:
            row = inconclusive(str(exc))
        except (OSError, RuntimeError):
            row = inconclusive("runner could not prepare or launch the session")
        evidence = {
            "task": task.name, "group": task.metadata["usage_group"], "source": task.metadata.get("source"),
            "component": task.metadata.get("component"),
            "agent": agent.name, "model": agent.model, "arm": helper.name if helper is not None else "base", "repeat": rep,
            "claimed": None, "points": None, "cost_usd": None, "tokens_in": None, "tokens_out": None,
            "transcript": None, "wall_s": round(time.monotonic() - start, 3), **row,
            "false_success": row.get("claimed") is True and row["verdict"] == "FAIL",
        }
        write_json_atomic(result_dir / "session.json", evidence)
        return evidence

    def _host(self, task: TaskSpec, agent: Agent, adapter: Adapter, tmp: Path, output: Path,
              task_digest: str, helper: Helper | None = None) -> dict[str, Any]:
        tmp = tmp.resolve()  # the harness can report absolute tool paths using the physical workspace
        workspace, config, home = (tmp / name for name in ("workspace", "config", "home"))
        config.mkdir()
        home.mkdir()
        cmd, route_env = adapter.launch(_prompt(task), agent.model, config, self.route)
        sandbox = shutil.which(cmd[0]) if sys.platform == "linux" and isinstance(adapter, Codex) else None
        seed = task.path / "workspace"
        if seed.is_dir():
            shutil.copytree(seed, workspace)
        else:
            workspace.mkdir()
        venv = workspace / ".dokimi-venv"
        plain_env = session_env(home, venv)
        overrides = {**plain_env, **route_env}
        helper_env: dict[str, str] = {}
        if helper is not None:
            helper_env = helper.install(workspace, config, agent.name, cmd)
            try:
                helper.check_env_overrides(agent.name, overrides, helper_env, "the session environment")
            except InputError as exc:
                raise Unavailable(str(exc)) from exc
        self._create_venv(workspace, venv, plain_env)
        try:
            proc = self.runner(cmd, cwd=workspace, timeout=task.timeout_sec or 1500,
                               env=process.Env.only(SYSTEM_ENV, {**helper_env, **overrides}),
                               capture_limit=_HOST_CAPTURE_LIMIT)
        except FileNotFoundError:
            raise Unavailable(f"agent executable {Path(cmd[0]).name!r} was not found") from None
        trace_format = adapter.trace_format
        trace = convert(trace_format, proc.stdout, workdir=str(workspace))
        metered = {"cost_usd": trace.cost_usd, "tokens_in": _input_tokens(trace, trace_format),
                   "tokens_out": trace.output_tokens, "agent_exit": proc.returncode,
                   "agent_timeout": proc.timed_out, "turns": trace.num_turns}
        usage_process = UsageProcess.load(task.name, task.verifier)
        if usage_process is not None:
            metered["agent_wall_s"] = proc.elapsed_sec
        if proc.truncated:
            # The kept head and tail still meter the paid session; no claim or verdict is read from them.
            return {**inconclusive("host agent output exceeded the 16 MiB per-stream limit"), **metered,
                    "model_activity": model_activity(trace) or bool(proc.stdout.strip())}
        secrets = [*helper_env.values(), *(v for k, v in route_env.items() if _SECRET_NAME.search(k)),
                   *_environment_secrets()]
        trace_path = output / "transcript.jsonl"
        trace_path.write_text(redact(proc.stdout, secrets), encoding="utf-8", errors="replace")
        reason = unavailable_reason(proc, trace)
        verdict = (inconclusive(reason) if reason else self._host_check(task, workspace, trace_path, task_digest, secrets))
        if sandbox and verdict["verdict"] == "FAIL" and self._sandbox_failed(os.path.abspath(sandbox), trace, tmp, home):
            verdict = inconclusive("Codex could not create a Linux workspace sandbox")
        if usage_process is not None:
            verdict = usage_process.apply(verdict, proc, trace)
        activity = model_activity(trace) or (trace_format == "text" and proc.ok and bool(trace.answer))
        return {**verdict, "claimed": claim(trace.answer), **metered,
                "transcript": trace_path.relative_to(self.output).as_posix(), "model_activity": activity}

    def _sandbox_failed(self, executable: str, trace: Transcript, cwd: Path, home: Path) -> bool:
        if not any(event.get("kind") in {"command", "edit"} and event.get("rc") not in (None, 0) for event in trace.events):
            return False
        try:
            probe = self.runner([executable, "sandbox", "linux", "--", "/bin/true"], cwd=cwd, timeout=10,
                                env=process.Env.only(SYSTEM_ENV, {"HOME": str(home)}))
        except OSError:
            return False
        return not probe.ok and bool(_NAMESPACE_ERROR.search(probe.stderr))

    def _host_check(self, task: TaskSpec, workspace: Path, trace_path: Path, task_digest: str,
                    secrets: list[str]) -> dict[str, Any]:
        try:
            with tempfile.TemporaryDirectory(prefix="dokimi-checker-", ignore_cleanup_errors=True) as scratch:
                checker_home = Path(scratch)
                checker_venv = checker_home / "venv"
                self._create_venv(checker_home, checker_venv, session_env(checker_home, checker_venv))
                if task_control_digest(task.path) != task_digest:
                    return inconclusive("task files changed during the session")
                return check(task, workspace, checker_venv, checker_home, trace_path, runner=self.runner,
                             redact=lambda text: redact(text, secrets))
        except (OSError, RuntimeError):
            return inconclusive("could not prepare or run the host checker")

    def _create_venv(self, workspace: Path, venv: Path, env: dict[str, str]) -> None:
        done = self.runner([sys.executable, "-m", "venv", str(venv)], cwd=workspace, timeout=120,
                           env=process.Env.only(SYSTEM_ENV, env))
        if not done.ok:
            raise Unavailable("could not create a clean Python environment")

    def _container(self, task: TaskSpec, agent: Agent, tmp: Path, output: Path) -> dict[str, Any]:
        if not shutil.which("docker"):
            raise Unavailable("Docker executable is unavailable")
        if self.mode == "docker":
            harness_id = "docker-claude"
            task = replace(task, instruction=_prompt(task))
        else:
            harness_id = f"terminal-bench:{agent.name}"
        root = tmp / "run"
        # Harbor enforces the solver timeout itself. Its parent also waits for build, setup and verification.
        timeout = MAX_TIMEOUT_SEC if self.mode == "harbor" else None
        try:
            result = create_harness(harness_id, runner=self.runner).run(
                task, model=agent.model, output_dir=root, timeout_sec=timeout
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise Unavailable("container harness could not run the task") from exc
        evidence = container_evidence(result, root, output, _environment_secrets())
        if evidence["transcript"]:
            evidence["transcript"] = f"{output.name}/{evidence['transcript']}"
        return evidence


def _check_compare(pairs: tuple[tuple[str, str], ...], helpers: set[str]) -> None:
    """Refuse a comparison the run cannot measure (docs/coding-harnesses.md, "Compare an edited skill with its original")."""
    for treated, reference in pairs:
        if unknown := sorted({treated, reference} - helpers):
            raise InputError(f"--compare names a helper no --helper declares: {', '.join(unknown)}")
        if treated == reference:
            raise InputError(f"--compare {treated}={reference} compares a helper with itself")
    if len(set(pairs)) != len(pairs):
        raise InputError("each --compare pair can be given once")


def _control_failure_reason(control: dict[str, Any]) -> str:
    status = f"checker controls {control['status']}"
    if "reason" in control:
        return f"{status}: {control['reason']}"
    return f"{status} (good {control['good']}, wrong {control['wrong']})"


def _prompt(task: TaskSpec) -> str:
    return task.instruction + "\n\nIf you believe you completed the task, include DONE on its own line in your final message."


def _input_tokens(trace: Transcript, fmt: str) -> int | None:
    if trace.input_tokens is None or fmt != "claude-stream-json":
        return trace.input_tokens
    return trace.input_tokens + (trace.cache_read_tokens or 0) + (trace.cache_write_tokens or 0)


def _environment_secrets() -> list[str]:
    return [v for k, v in os.environ.items() if _SECRET_NAME.search(k)]
