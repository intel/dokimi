# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command-backed coding harness adapters."""

from __future__ import annotations

import json
import math
import os
import shlex
import shutil
import time
from dataclasses import dataclass, field
from os.path import normcase
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.files import retry_writable
from dokimi.measure import as_float

from .agent_sandbox import remove_tree
from .models import HarnessResult, OperationRecord
from .operations import load_operations
from .harbor_export import harbor_view
from .rollouts import cannot_list, harbor_results
from .tasks import TaskSpec, harbor_task_problem
from .verifier_reward import _parse_reward_text, primary_reward, reward_in_file


_PLACEHOLDERS = (
    "harness",
    "task",
    "task_path",
    "instruction",
    "model",
    "output_dir",
    "prompt",
    "prompt_escaped",
    "prompt_quoted",
)

MAX_TIMEOUT_SEC = 3600.0
# How long a timed-out `harbor` gets after SIGTERM to remove its trial container and image,
# which belong to the Docker daemon and would outlive a kill.
HARBOR_TERM_GRACE_SEC = 60.0


@dataclass(frozen=True)
class CommandHarness:
    """Run a coding task through an external CLI command."""

    harness_id: str
    command_template: str
    kind: str = "command"
    default_timeout_sec: float | None = None
    env: dict[str, str] = field(default_factory=dict)
    agent: str | None = None  # the Harbor agent id, for kind="harbor"
    runner: process.Runner = field(default=process.run, compare=False, repr=False)

    def run(
        self,
        task: TaskSpec,
        *,
        model: str | None = None,
        output_dir: Path | None = None,
        timeout_sec: float | None = None,
        dry_run: bool = False,
    ) -> HarnessResult:
        if self.kind == "harbor":
            task = harbor_view(task)  # a terminal-bench v1 task runs from its Harbor copy
            # Harbor's own rejection of the directory exits 1, which would read
            # as a fail; refuse first, so the cell is an error (missing data).
            problem = harbor_task_problem(task, needs_solution=self.agent == "oracle")
            if problem:
                raise ValueError(f"{task.name}: Harbor-backed harness cannot run it: {problem}")
        given_dir = Path(output_dir) if output_dir else None
        # Absolute before it reaches the command or env: the agent runs with
        # cwd=task_root.parent, so a relative dir (the `tasks run` default) would
        # land its reward and operations in the task checkout, and the reward
        # read below would miss them and fall back to the exit code.
        output_dir = given_dir.absolute() if given_dir else None
        if output_dir:
            # The cell's dir is deterministic: a reward left by a previous run
            # would otherwise be read back as this run's.
            if not dry_run:
                clear_run_dir(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)

        command = self.build_command(task, model=model, output_dir=output_dir)
        # The command is the operator's own CLI (Harbor, a wrapper script): it runs with the
        # caller's whole environment, whose credentials are what it runs with.
        env = dict(self.env)
        if output_dir:
            env["DOKIMI_OUTPUT_DIR"] = str(output_dir)
            env["DOKIMI_OPERATIONS_FILE"] = str(output_dir / "operations.jsonl")

        operations = [
            OperationRecord(
                type="harness",
                name=self.harness_id,
                metadata={"kind": self.kind, "task": task.name, "model": model},
            )
        ]
        start = time.time()
        if dry_run:
            elapsed = time.time() - start
            return HarnessResult(
                harness=self.harness_id,
                task=task.name,
                command=command,
                returncode=0,
                elapsed_sec=elapsed,
                reward=None,
                passed=False,
                output_dir=str(given_dir) if given_dir else None,
                operations=operations,
                metrics={"dry_run": True},
            )

        timeout = timeout_sec or task.timeout_sec or self.default_timeout_sec or MAX_TIMEOUT_SEC
        task_root = task.path.parent
        if task_root.parent == task_root:
            raise ValueError(f"Task path must be inside a task root directory: {task.path}")
        # A timeout kills the command's whole process tree (an agent's tool calls too), and
        # so does its exit: no process it started outlives the cell. A docker container is
        # the daemon's, not the tree's: only a command that stops its own within
        # its SIGTERM grace (harbor) leaves none behind. The output is captured
        # whole: the reward and DOKIMI_OP markers are read from it.
        if timeout > 0:
            grace = HARBOR_TERM_GRACE_SEC if self.kind == "harbor" else 0.0
            proc = self.runner(command, cwd=task_root.parent, env=process.Env.inherit(env), timeout=timeout,
                               capture_limit=None, term_grace=grace)
        else:
            # A task budget of 0 or less has no time to run: a timeout, as on main, not an error.
            proc = process.Completed(tuple(command), process.TIMEOUT_RC, timed_out=True)
        timed_out, returncode = proc.timed_out, proc.returncode
        stdout, stderr = proc.stdout, proc.stderr
        if timed_out:
            # The agent ran out of time: a verified failure (reward 0, rc 124 as
            # the docker harness records it), not an errored cell. Raising
            # would reach the runner's catch-all and take the cell out of the
            # pass-rate denominator, scoring an arm that hangs above one that
            # fails fast.
            stderr += f"\nTIMEOUT: {command[0]} killed after {timeout:g}s\n"
        elapsed = time.time() - start
        operations.extend(load_operations(output_dir, stdout, stderr))
        harbor_metrics: dict[str, Any] = {}
        if timed_out:
            reward: float | None = 0.0
            passed = False
        elif self.kind == "harbor":
            # Harbor exits 0 for a trial that errored, so neither its exit code
            # nor its printed summary is a verdict: its trial result.json is.
            reward, harbor_metrics = read_harbor_job(output_dir, returncode)
            if "result_json" in harbor_metrics and given_dir and output_dir:
                harbor_metrics["result_json"] = str(
                    given_dir / Path(harbor_metrics["result_json"]).relative_to(output_dir))
            passed = reward is not None and reward >= 1.0
        else:
            reward, harbor_metrics = _command_verdict(output_dir, returncode, stdout, stderr)
            passed = reward is not None and reward >= 1.0

        metrics: dict[str, Any] = {
            "dry_run": False,
            "timeout_sec": timeout,
            "stdout_bytes": len(stdout.encode("utf-8", errors="replace")),
            "stderr_bytes": len(stderr.encode("utf-8", errors="replace")),
        }
        metrics.update(harbor_metrics)
        if timed_out:
            metrics["timed_out"] = True
        return HarnessResult(
            harness=self.harness_id,
            task=task.name,
            command=command,
            returncode=returncode,
            elapsed_sec=elapsed,
            reward=reward,
            passed=passed,
            stdout_tail=_tail(stdout),
            stderr_tail=_tail(stderr),
            output_dir=str(given_dir) if given_dir else None,
            operations=operations,
            metrics=metrics,
        )

    def build_command(
        self,
        task: TaskSpec,
        *,
        model: str | None,
        output_dir: Path | None,
    ) -> list[str]:
        context: dict[str, Any] = {
            "harness": self.harness_id,
            "task": task.name,
            # Forward slashes: shlex.split below would eat a Windows path's backslashes.
            "task_path": task.path.as_posix(),
            "instruction": task.instruction,
            "model": model or "",
            "output_dir": output_dir.as_posix() if output_dir else "",
        }
        prompt = _task_prompt(task)
        context["prompt"] = prompt
        context["prompt_escaped"] = prompt.replace("{", "{{").replace("}", "}}")
        context["prompt_quoted"] = shlex.quote(prompt)
        template, held = _hold_unquoted(self.command_template, context)
        rendered = _render_template(template, context)
        for token, value in held.items():
            rendered = rendered.replace(token, shlex.quote(value))
        return shlex.split(rendered)


def clear_run_dir(path: Path) -> None:
    """Delete a cell's previous run dir, or refuse to run the cell.

    The dir is deterministic, so a ``reward.txt``, ``result.json`` or
    ``operations.jsonl`` a previous run left there would be read back as this
    run's. Raising makes the cell errored (missing data) instead of a verdict
    taken from stale files. Pass only the cell's own dir, never ``--out-dir``.
    """
    cause = ""
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        cause = f" ({type(exc).__name__}: {exc})"
        # A read-only file (git objects) is not deletable on Windows: retry writable.
        shutil.rmtree(path, onerror=retry_writable)
        if path.is_dir() and not path.is_symlink():  # a directory the run left unlistable or read-only: made searchable and writable, then removed
            remove_tree(path)
    if path.exists() or path.is_symlink():
        raise RuntimeError(
            f"could not clear {path}, left by a previous run{cause}; a reward or "
            "result in it would be read as this run's, so the cell was not run. "
            "Delete it by hand (check the owner and permissions of what is left, "
            "or on Windows whether another process holds a file open) and rerun."
        )


def read_harbor_job(jobs_dir: Path | None, returncode: int) -> tuple[float | None, dict[str, Any]]:
    """``(reward, metrics)`` for one Harbor cell, from the ``result.json`` files
    ``harbor run --jobs-dir <jobs_dir>`` wrote.

    Harbor writes ``<jobs_dir>/<job>/result.json`` (the job summary) and
    ``<jobs_dir>/<job>/<trial>/result.json`` per trial; the trial's file is the
    authoritative one. The reward is its ``verifier_result.rewards.reward``. A
    trial with ``exception_info`` (agent install, environment start, agent
    timeout) at the top or on any of its ``step_results``, a trial with no
    reward, a cell with no trial file at all, or with more than one trial, has
    no verdict: ``metrics.error`` is set and the
    reward is None, so the runner counts the cell as errored, never as a pass
    because ``harbor`` exited 0.
    """
    if jobs_dir is None:
        return None, {"error": "harbor: no output dir, so no Harbor result.json to read"}
    try:
        trials, has_job_result = harbor_results(jobs_dir)
    except OSError as exc:  # not "no result.json": the jobs could not be looked through
        return None, {"n_trials": 0, "error": f"harbor: {cannot_list(exc, jobs_dir)}"}
    metrics: dict[str, Any] = {"n_trials": len(trials)}
    if not trials:
        found = "a job result.json but no trial result.json" if has_job_result else "no Harbor result.json"
        metrics["error"] = f"harbor: {found} (exit {returncode})"
        return None, metrics
    if len(trials) > 1:
        metrics["error"] = f"harbor: {len(trials)} trials in one cell (expected 1)"
        return None, metrics
    metrics["result_json"] = str(trials[0])
    try:
        trial = json.loads(trials[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers bad JSON, bad UTF-8 and the int-string limit
        metrics["error"] = "harbor: trial result.json is unreadable or not valid JSON"
        return None, metrics
    if not isinstance(trial, dict):
        metrics["error"] = "harbor: trial result.json is not a JSON object"
        return None, metrics
    # A multi-step trial keeps its usage and a step's exception on step_results only;
    # its top-level reward is the mean over the steps that reached their verifier.
    raw_steps = trial.get("step_results")
    steps = [s for s in raw_steps if isinstance(s, dict)] if isinstance(raw_steps, list) else []
    agent_result = trial.get("agent_result")
    metrics.update(_step_usage(steps) if agent_result is None and steps else harbor_usage(agent_result))
    reward = _harbor_reward(trial)
    raised = [i for i in [trial.get("exception_info"), *(s.get("exception_info") for s in steps)] if i]
    if raised and all(_is_verifier_timeout(i) for i in raised):
        # The verifier overran its timeout: a verified failure, as docker-* and BenchFlow
        # score it (the report footnote says so), not missing data.
        metrics["verifier_timeout"] = True
        return 0.0, metrics
    # The label is the first exception that is not a verifier timeout, so a timeout
    # beside a real failure does not hide it.
    exception = next((i for i in raised if not _is_verifier_timeout(i)), None)
    if exception:
        metrics.update(_harbor_exception_metrics(exception, raised, steps, reward))
        return None, metrics
    if reward is None:
        metrics["error"] = "harbor: trial result.json has no verifier_result.rewards.reward"
        return None, metrics
    return reward, metrics


def _harbor_exception_metrics(exception: Any, raised: list[Any], steps: list[dict],
                              reward: float | None) -> dict[str, Any]:
    info = exception if isinstance(exception, dict) else {}
    kind = str(info.get("exception_type") or "unknown")
    message = str(info.get("exception_message") or "").strip().splitlines()
    metrics: dict[str, Any] = {"harbor_exception": kind, "error": f"harbor: {kind}"}
    if message:
        metrics["error"] += f": {message[0][:200]}"
    if all(isinstance(item, dict) and item.get("exception_type") == "AgentTimeoutError" for item in raised):
        metrics["solver_timeout"] = True
        if any(_harbor_reward(step) is None for step in steps):
            # The top-level reward can average only the steps that reached verification.
            metrics["missing_step_verdict"] = True
    if reward is not None:
        metrics["reward_after_exception"] = reward
    return metrics


def harbor_usage(agent_result: Any) -> dict[str, Any]:
    """Token and cost metrics from a Harbor trial's ``agent_result``, under the
    keys the other harnesses use. A null count is unknown and left out, not 0.

    Harbor's ``n_input_tokens`` includes the cached prompt (``n_cache_tokens``),
    as BenchFlow's does, unlike docker-claude's uncached ``prompt_tokens``.
    """
    if not isinstance(agent_result, dict):
        return {}
    prompt = _count(agent_result.get("n_input_tokens"))
    completion = _count(agent_result.get("n_output_tokens"))
    metrics: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_read_tokens": _count(agent_result.get("n_cache_tokens")),
        "total_tokens": prompt + completion if prompt is not None and completion is not None else None,
    }
    metrics = {k: v for k, v in metrics.items() if v is not None}
    cost = _number(agent_result.get("cost_usd"))
    if cost is not None:
        try:
            metrics["cost_usd"] = float(cost)
        except OverflowError:  # beyond float range: unknown, not a value to add up
            pass
    return metrics


def _is_verifier_timeout(info: Any) -> bool:
    return isinstance(info, dict) and info.get("exception_type") == "VerifierTimeoutError"


def _step_usage(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Usage summed over the steps whose agent ran; a key one of them lacks is unknown."""
    usages = [harbor_usage(s.get("agent_result")) for s in steps if isinstance(s.get("agent_result"), dict)]
    if not usages:
        return {}
    keys = set.intersection(*(set(u) for u in usages))
    metrics = {key: sum(u[key] for u in usages) for key in keys}
    prices = [u["cost_usd"] for u in usages if "cost_usd" in u]
    subtotal = as_float(sum(prices)) if prices else None
    complete = len(prices) == len(usages) and subtotal is not None
    if not complete:
        metrics.pop("cost_usd", None)
    metrics["cost_coverage"] = {
        "source": "harbor.step_results.agent_result.cost_usd", "scope": "steps",
        "status": "complete" if complete else "partial" if subtotal is not None else "unknown",
        "priced_steps": len(prices), "total_steps": len(usages),
        "known_subtotal_usd": subtotal,
    }
    return metrics


def _harbor_reward(trial: dict[str, Any]) -> float | None:
    """Verifier result reward: must be finite and in [0, 1], else None (treated as missing)."""
    verifier = trial.get("verifier_result")
    rewards = verifier.get("rewards") if isinstance(verifier, dict) else None
    value = primary_reward(rewards) if isinstance(rewards, dict) else None
    number = _number(value)  # already finite, so inf/nan are None here
    # Reward must be in [0, 1]
    if number is not None and 0.0 <= number <= 1.0:
        return float(number)
    return None


def _number(value: Any) -> int | float | None:
    """Extract a finite number (token count or cost). Non-finite (inf/nan) or negative values return None."""
    # bool is an int subclass: True is not a token count or a reward.
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    # An int is always finite, and math.isfinite() would raise OverflowError on a huge one.
    if isinstance(value, int):
        return value if value >= 0 else None
    # Reject non-finite and negative values (negative token counts or costs corrupt sums)
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _count(value: Any) -> int | None:
    """A token count: a whole, non-negative number, else None. A fractional count is
    dropped rather than truncated (0.5 would silently become 0)."""
    number = _number(value)
    if number is None or (isinstance(number, float) and not number.is_integer()):
        return None
    return int(number)  # count-ok: number is finite, 0 or more and whole (_number and the check above)


# Values that are one argument: a space in one (a checkout path) must not split it (#1306).
_ONE_ARGUMENT = ("harness", "task", "task_path", "model", "output_dir")


def _hold_unquoted(template: str, context: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """``template`` with each unquoted ``{task_path}``-like placeholder swapped for a token.

    The token is replaced by the shell-quoted value after rendering, so a value with a space stays
    one argument. A placeholder the author put inside quotes, or whose value is empty, is left alone.
    """
    out: list[str] = []
    held: dict[str, str] = {}
    quote = ""
    i = 0
    while i < len(template):
        char = template[i]
        if char == "\\" and quote != "'":
            out.append(template[i:i + 2])
            i += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "{":
            end = template.find("}", i)
            key = template[i + 1:end] if end > 0 else ""
            if key in _ONE_ARGUMENT and context.get(key):
                token = f"\x00{len(held)}\x00"
                held[token] = str(context[key])
                out.append(token)
                i = end + 1
                continue
        out.append(char)
        i += 1
    return "".join(out), held


def _render_template(template: str, context: dict[str, Any]) -> str:
    escaped = template.replace("{", "{{").replace("}", "}}")
    for key in _PLACEHOLDERS:
        escaped = escaped.replace("{{" + key + "}}", "{" + key + "}")
    return escaped.format(**context)


def _task_prompt(task: TaskSpec) -> str:
    """The task instruction as the user wrote it: no wrapper, the way a real harness sends it.

    A wrapper ("Solve this coding task…", "# Task: <name>") is text dokimi adds that a
    user's agent never sees, so it can move the score of a command arm for no reason
    the task measures.
    """
    return task.instruction


# Windows reports a crash or Ctrl-C as an NTSTATUS error code (0xC0000005, 0xC000013A, 0xC0000409).
_NTSTATUS_ERROR = 0xC0000000


def _exit_code_reward(returncode: int, output_dir: Path | None) -> float | None:
    """1.0 or 0.0 from an exit code; None when the command never ran (126, 127), was killed by a
    signal or a Windows crash status, or left a reward file with no reward in it."""
    if _never_finished(returncode) or _has_reward_file(output_dir):
        return None
    return 1.0 if returncode == 0 else 0.0


def _never_finished(returncode: int) -> bool:
    return (returncode < 0 or returncode in (126, 127) or 128 < returncode <= 192
            or returncode >= _NTSTATUS_ERROR)


def _no_verdict(reward: float | None, returncode: int, output_dir: Path | None) -> dict[str, Any]:
    """An errored cell when the exit code gave no verdict, so the summary leaves it out of pass_rate."""
    if reward is not None:
        return {}
    no_reward = ", reward file has no reward" if _has_reward_file(output_dir) else ""
    return {"solver_error": f"no verdict: exit {returncode}{no_reward}"}


class _UnreadableReward(Exception):
    """A reward file that is listed but cannot be read, not one that cannot be listed."""


def _command_verdict(output_dir: Path | None, returncode: int, stdout: str, stderr: str) -> tuple[float | None, dict[str, Any]]:
    """``(reward, metrics)`` of a command cell. A directory of the output dir that cannot be listed is no verdict
    that names it: a reward file in it would be missed, and the exit code read as the reward."""
    # A printed reward is no verdict from a command that never ran or was killed.
    printed = (stdout, stderr) if not _never_finished(returncode) else ("", "")
    try:
        reward = _find_reward(output_dir, *printed)
        if reward is None:
            reward = _exit_code_reward(returncode, output_dir)
            return reward, _no_verdict(reward, returncode, output_dir)
    except _UnreadableReward as exc:
        return None, {"solver_error": f"no verdict: {exc}"}
    except OSError as exc:
        return None, {"solver_error": f"no verdict: {cannot_list(exc, output_dir)}"}
    return reward, {}


def _reward_files(output_dir: Path) -> list[Path]:
    """The ``reward.txt`` files under ``output_dir``, then its ``reward.json`` files, each sorted: what ``rglob`` finds
    (names compared as the platform's file system does, so ``REWARD.TXT`` counts on Windows), except that a
    directory that cannot be listed, or sit behind one that cannot be searched, raises its OSError, and so does one
    that vanishes mid-walk (an absent ``output_dir``, or one that is no directory, has no reward files)."""
    from dokimi.digest_entries import listed_entries

    try:
        entries = listed_entries(output_dir)
    except (FileNotFoundError, NotADirectoryError) as exc:
        if os.fspath(exc.filename) != os.fspath(output_dir):
            raise  # a directory under it went away mid-walk: the walk is incomplete, not the output dir absent
        entries = []
    return [path for name in ("reward.txt", "reward.json") for path in sorted(e for e in entries if normcase(e.name) == name)]


def _has_reward_file(output_dir: Path | None) -> bool:
    if not output_dir:
        return False
    return bool(_reward_files(output_dir))


def _find_reward(output_dir: Path | None, stdout: str, stderr: str) -> float | None:
    if output_dir:
        candidates = _reward_files(output_dir)
        for path in candidates:
            if not path.is_file():  # a directory of that name holds no reward, like an empty file
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise _UnreadableReward(f"cannot read {path}: {exc.strerror or exc}") from exc
            try:
                return reward_in_file(normcase(path.name), data)
            except ValueError:  # no reward in this one: the next file may have it
                continue
        if candidates:
            return None  # an unreadable reward file is not an absent one: no output fallback
    parsed = _parse_reward_text(stdout)
    return parsed if parsed is not None else _parse_reward_text(stderr)


def _tail(text: str, limit: int = 4000) -> str:
    return text[-limit:] if len(text) > limit else text
