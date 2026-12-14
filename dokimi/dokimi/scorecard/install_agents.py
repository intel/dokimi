# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Paid Install-group sessions: agent choice (no channel hint) and fixed-channel runs.

Each session runs one coding agent on the host through the ``agent run`` adapters, reads the channel from
the commands it ran (``install.detect_channel``) and runs the profile's golden path in the env it left.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.agent_run.adapters import Adapter, Route, Unavailable
from dokimi.agent_run.checker import SYSTEM_ENV, session_env, venv_bin
from dokimi.agent_run.container import model_activity
from dokimi.files import raise_unlistable
from dokimi.harnesses.solver_stream import redact
from dokimi.repos.events import convert
from dokimi.repos.transcript import Transcript

from . import install

_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|PASSWD|AUTH|SECRET|KEY|PROXY", re.IGNORECASE)
_CAPTURE_LIMIT = 16 * 1024 * 1024
_SOURCES = (  # (source the agent says it used, regex over its final answer and fetched URLs); first match wins
    ("llms.txt", r"llms(-full)?\.txt"),
    ("pypi-page", r"pypi\.org/project"),
    ("docs", r"\b(documentation|docs|readme|quick ?start|getting started)\b"),
    ("search", r"\b(searched|search results?|web search)\b"),
)


@dataclass(frozen=True)
class Session:
    """One agent session to run: ``channel`` is None for an agent-choice run."""

    agent: str
    model: str
    repeat: int
    channel: str | None = None


def fixed_prompt(manifest: dict[str, Any], channel: str) -> str:
    """The agent-choice prompt plus one sentence that names the channel to install from."""
    spec, error = install.resolve(manifest, channel)
    if spec is None:
        raise ValueError(error)
    if spec["kind"] == "conda":
        where = f"with conda from the {spec['channel']} channel"
    elif spec.get("index_url") or spec.get("extra_index_urls"):
        where = f"with pip from the index {spec.get('index_url') or spec['extra_index_urls'][0]}"
    else:
        where = "with pip from PyPI"
    return f"{manifest['agent_choice']['prompt']}\n\nInstall the product {where}."


def plan(manifest: dict[str, Any], agents: list[tuple[str, str]], *, choice: bool, fixed: list[str],
         os_name: str) -> tuple[list[Session], list[str]]:
    """The sessions to run and the reasons some are NOT RUN, nothing launched."""
    ac = manifest["agent_choice"]
    repeats = int(ac.get("repeats") or 5)
    skipped = []
    if ac.get("os") and os_name not in ac["os"]:
        skipped.append(f"agent_choice.os is {', '.join(ac['os'])}; host is {os_name}")
        return [], skipped
    channels: list[str | None] = [*([None] if choice else []), *fixed]
    sessions = [Session(name, model, rep, channel) for channel in channels for name, model in agents
                for rep in range(1, repeats + 1)]
    return sessions, skipped


def run_session(manifest: dict[str, Any], session: Session, adapter: Adapter, route: Route, out: Path, *,
                runner: process.Runner = process.run, timeout: float = 1500) -> dict[str, Any]:
    """Run one session and score it. Never raises for an environment problem: it records INCONCLUSIVE."""
    row: dict[str, Any] = {"agent": session.agent, "model": session.model, "repeat": session.repeat,
                           "requested_channel": session.channel}
    out.mkdir(parents=True)
    prompt = fixed_prompt(manifest, session.channel) if session.channel else manifest["agent_choice"]["prompt"]
    try:
        with tempfile.TemporaryDirectory(prefix="dokimi-choice-", ignore_cleanup_errors=True) as scratch:
            row.update(_launch(manifest, session, adapter, route, prompt, Path(scratch), out, runner, timeout))
    except Unavailable as exc:
        row.update(status="INCONCLUSIVE", reason=str(exc))
    except OSError:
        row.update(status="INCONCLUSIVE", reason="runner could not prepare or launch the session")
    return row


def _launch(manifest: dict[str, Any], session: Session, adapter: Adapter, route: Route, prompt: str, tmp: Path,
            out: Path, runner: process.Runner, timeout: float) -> dict[str, Any]:
    workspace, config, home = (tmp / name for name in ("workspace", "config", "home"))
    for path in (workspace, config, home):
        path.mkdir()
    venv = workspace / ".venv"
    env = session_env(home, venv)
    if not runner([sys.executable, "-m", "venv", str(venv)], cwd=workspace, timeout=120,
                  env=process.Env.only(SYSTEM_ENV, env)).ok:
        raise Unavailable("could not create a clean Python environment")
    cmd, route_env = adapter.launch(prompt, session.model, config, route)
    manager_env = {"MAMBA_ROOT_PREFIX": str(home / "mamba"), "CONDA_ENVS_PATH": str(home / "conda-envs")}
    try:
        proc = runner(cmd, cwd=workspace, timeout=timeout, capture_limit=_CAPTURE_LIMIT,
                      env=process.Env.only(SYSTEM_ENV, {**env, **route_env, **manager_env}))
    except FileNotFoundError:
        raise Unavailable(f"agent executable {Path(cmd[0]).name!r} was not found") from None
    trace = convert(adapter.trace_format, proc.stdout, workdir=str(workspace))
    secrets = [*(v for k, v in route_env.items() if _SECRET_NAME.search(k)),
               *(v for k, v in os.environ.items() if _SECRET_NAME.search(k))]
    (out / "transcript.jsonl").write_text(redact(proc.stdout, secrets), encoding="utf-8", errors="replace")
    metered = {"cost_usd": trace.cost_usd, "tokens_out": trace.output_tokens, "agent_exit": proc.returncode,
               "transcript": f"{out.name}/transcript.jsonl"}
    if proc.returncode in {126, 127} or proc.truncated or not model_activity(trace):
        return {**metered, "status": "INCONCLUSIVE", "reason": "agent did not run or its output was cut"}
    scored = score(manifest, session, trace, [workspace, home], runner)
    if scored["command"] is not None:
        scored["command"] = redact(scored["command"], secrets)
    return {**metered, **scored}


def commands(trace: Transcript) -> list[str]:
    return [str(e.get("text") or "") for e in trace.events
            if e.get("kind") == "command" and e.get("rc") == 0 and not e.get("denied")]


def said_source(answer: str) -> str:
    """Where the agent says it learned the install command: llms.txt, PyPI page, docs, search, else memory."""
    return next((name for name, rx in _SOURCES if re.search(rx, answer or "", re.I)), "memory")


def score(manifest: dict[str, Any], session: Session, trace: Transcript, roots: list[Path],
          runner: process.Runner) -> dict[str, Any]:
    """The channel the agent used, its judgement, and the golden path in the env it left."""
    found = install.detect_channel(commands(trace), list(manifest["agent_choice"]["packages"]))
    golden = _golden(manifest, roots, runner)
    row = {"channel": found["channel"], "command": found["command"], "channels_seen": found["all"],
           "source": said_source(trace.answer), "judgement": install.judge_choice(manifest, found["channel"]),
           "golden": golden["status"], **({"golden_reason": golden["reason"]} if "reason" in golden else {})}
    if session.channel is None:
        return {**row, "status": "SCORED"}
    if found["channel"] != session.channel:
        return {**row, "status": "FAIL", "reason": f"asked for {session.channel}, agent installed from {found['channel']}"}
    return {**row, "status": golden["status"], **({"reason": golden["reason"]} if "reason" in golden else {})}


def _golden(manifest: dict[str, Any], roots: list[Path], runner: process.Runner) -> dict[str, Any]:
    os_name = install.host_os()
    golden = next((p.get("golden_path") for p in manifest.get("profiles") or []
                   if (not p.get("os") or p["os"] == os_name) and p.get("golden_path")), None)
    if not golden:
        return {"status": "INCONCLUSIVE", "reason": f"no golden_path for {os_name}"}
    pythons = agent_pythons(roots)
    if not pythons:
        return {"status": "INCONCLUSIVE", "reason": "no Python environment found where the agent worked"}
    result: dict[str, Any] = {}
    for python in pythons:
        result = install.golden_check(python, golden, roots[0], runner=runner)
        if result["status"] == "PASS":
            break
    return result


def agent_pythons(roots: list[Path], depth: int = 4) -> list[Path]:
    """Interpreters of the venvs (``pyvenv.cfg``) and conda envs (``conda-meta``) under ``roots``."""
    found: list[Path] = []
    for root in roots:
        try:
            for dirpath, dirnames, filenames in os.walk(root, onerror=raise_unlistable):
                here = Path(dirpath)
                if "pyvenv.cfg" in filenames:
                    found.append(venv_bin(here) / ("python.exe" if os.name == "nt" else "python"))
                elif "conda-meta" in dirnames:
                    found.append(install.env_python(here, "conda"))
                if len(here.relative_to(root).parts) >= depth:
                    dirnames.clear()
        except OSError:
            continue  # an unlistable env is not one the golden path can use
    return [p for p in found if p.is_file()]
