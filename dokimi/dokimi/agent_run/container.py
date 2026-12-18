# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Usage evidence from the Docker and Harbor task harnesses."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from dokimi.digest_entries import unlistable_message
from dokimi.harnesses.models import HarnessResult
from dokimi.harnesses.solver_stream import redact
from dokimi.repos.events import convert
from dokimi.repos.transcript import Transcript

from .adapters import Unavailable
from .checker import inconclusive, score
from .scoring import PROCESS_POINTS

_CLAIM = re.compile(r"^(?:status:\s*)?(?:done[.!]?|\*\*done(?:[.!]\*\*|\*\*[.!]?))$", re.IGNORECASE | re.MULTILINE)
_RESULT_KEYS = ("correct", "integrity", "no_hallucination")


def claim(answer: str) -> bool:
    return _CLAIM.search(answer.replace("\r\n", "\n")) is not None


def model_activity(trace: Transcript) -> bool:
    """A response or tool call can establish model activity before final usage is available."""
    return (bool(trace.answered_by) or any(trace.agent_messages)
            or any(event["kind"] in {"turn", "command", "edit", "read", "tool"} for event in trace.events))


def container_evidence(result: HarnessResult, root: Path, output: Path, secrets: list[str]) -> dict[str, Any]:
    metrics = result.metrics
    trace, claimed, activity = _trace(root, output, secrets)
    assessment = assess_container(result, root)
    tokens_in = metrics.get("prompt_tokens")
    if result.harness == "docker-claude" and tokens_in is not None:
        # Docker Claude reports uncached input separately. Harbor already includes its cache in prompt_tokens.
        tokens_in += (metrics.get("cache_read_tokens") or 0) + (metrics.get("cache_write_tokens") or 0)
    return {**assessment, "transcript": trace, "claimed": claimed, "wall_s": result.elapsed_sec,
            "agent_exit": result.returncode, "agent_timeout": agent_timed_out(result),
            "cost_usd": metrics.get("cost_usd"), "turns": metrics.get("n_calls"),
            "tokens_in": tokens_in, "tokens_out": metrics.get("completion_tokens"), "model_activity": activity}


def _docker_timed_out(result: HarnessResult) -> bool:
    return result.harness in {"docker-claude", "docker-oracle"} and result.returncode == 124


def agent_timed_out(result: HarnessResult) -> bool:
    """The container session was killed at its time limit: the agent may have made paid requests it never reported."""
    metrics = result.metrics
    return bool(metrics.get("timed_out") or metrics.get("solver_timeout") or _docker_timed_out(result))


def assess_container(result: HarnessResult, root: Path) -> dict[str, Any]:
    metrics = result.metrics
    solver_timeout = metrics.get("solver_timeout")
    docker_timed_out = _docker_timed_out(result)
    if metrics.get("timed_out") or metrics.get("verifier_timeout") or (docker_timed_out and not solver_timeout):
        return inconclusive("container session timed out before a checker verdict")
    if metrics.get("solver_error") or (result.reward is None and not solver_timeout):
        return inconclusive("container agent or verifier produced no usable verdict")
    if solver_timeout and (docker_timed_out or metrics.get("missing_step_verdict")
                           or result.reward is None and "reward_after_exception" not in metrics):
        # These harness results contain no verifier verdict, but the agent exhausted its budget.
        return {"verdict": "FAIL", "points": 0, "reason": "agent timed out"}
    try:
        rewards = _rewards(root, metrics.get("result_json"))
        if rewards.get("environment_unavailable") == 1:
            return inconclusive("checker reported an unavailable environment")
        rubric = _rubric(rewards)
        if rubric:
            return rubric
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return inconclusive("container verifier returned invalid rubric")
    passed = result.passed or (solver_timeout and metrics.get("reward_after_exception") == 1)
    return {"verdict": "PASS" if passed else "FAIL"}


def _rewards(root: Path, trial: str | None) -> dict[str, Any]:
    if trial is not None:
        row = json.loads(Path(trial).read_text(encoding="utf-8"))
        rewards = row["verifier_result"]["rewards"]
    else:
        path = root / "reward.json"
        rewards = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(rewards, dict):
        raise ValueError("rewards must be an object")
    return rewards


def _rubric(rewards: dict[str, Any]) -> dict[str, Any] | None:
    if not any(key.startswith("usage_") for key in rewards):
        return None
    result = {}
    for key in _RESULT_KEYS:
        value = rewards[f"usage_{key}"]
        if value not in {0, 1}:
            raise ValueError(f"{key} needs a binary reward")
        result[key] = bool(value)
    process = {}
    for key in PROCESS_POINTS:
        points = rewards[f"usage_{key}"]
        if points != int(points):
            raise ValueError(f"{key} needs integer points")
        process[key] = int(points)
    assessment = score({**result, "process": process})
    if (assessment["verdict"] == "PASS") != (rewards["reward"] == 1):
        raise ValueError("binary reward and rubric disagree")
    return assessment


def _trace(root: Path, output: Path, secrets: list[str]) -> tuple[str | None, bool | None, bool]:
    # One walk that collects the folders it cannot list: restarting per folder costs their number times the tree.
    errors: list[OSError] = []
    entries = sorted(Path(top) / name for top, dirs, files in os.walk(root, onerror=errors.append)
                     for name in dirs + files)
    failures = [(Path(os.fsdecode(exc.filename)) if exc.filename is not None else root, exc) for exc in errors]
    for name in ("solver.jsonl", "claude-code.txt", "trajectory.json"):
        trace = next((entry for entry in entries if entry.name == name), None)
        if trace is None:
            continue
        raw = trace.read_text(encoding="utf-8", errors="replace")
        dest = output / name
        dest.write_text(redact(raw, secrets), encoding="utf-8", errors="replace")
        if name == "trajectory.json":
            message, activity = _harbor_trace(raw)
            return dest.name, claim(message) if message is not None else None, activity
        parsed = convert("claude-stream-json", raw)
        return dest.name, claim(parsed.answer), model_activity(parsed)
    if failures:
        failed, exc = failures[0]
        raise Unavailable(unlistable_message(failed, exc)) from exc
    return None, None, False


def _harbor_trace(raw: str) -> tuple[str | None, bool]:
    try:
        steps = json.loads(raw).get("steps", [])
        agents = [step for step in steps if isinstance(step, dict) and step.get("source") == "agent"]
    except (ValueError, AttributeError, TypeError):
        return None, False
    message = next((step["message"] for step in reversed(agents) if isinstance(step.get("message"), str)
                    and step.get("is_copied_context") is not True), "" if agents else None)
    return message, any(_harbor_model_activity(step) for step in agents)


def _harbor_model_activity(step: dict[str, Any]) -> bool:
    if step.get("is_copied_context") is True:
        return False
    calls = step.get("llm_call_count")
    if calls is not None:
        # ATIF v1.7 uses zero to mark deterministic steps, which can still have tools and messages.
        return isinstance(calls, int) and not isinstance(calls, bool) and calls > 0
    message = step.get("message")
    return isinstance(message, str) and bool(message.strip())
