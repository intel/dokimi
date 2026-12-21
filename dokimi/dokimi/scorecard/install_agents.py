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
from dokimi.agent_run.diagnostics import unavailable_reason
from dokimi.files import raise_unlistable
from dokimi.harnesses.network_policy import redact as redact_urls
from dokimi.harnesses.solver_stream import redact
from dokimi.repos.events import convert
from dokimi.repos.shell_split import split_script
from dokimi.repos.shell_walk import unwrap_shell
from dokimi.repos.transcript import Transcript

from . import install
from .install_command_args import MAMBA_ROOT_OPTIONS, command_arguments
from .install_golden import unsupported

_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|PASSWD|AUTH|SECRET|KEY|PROXY", re.IGNORECASE)
_CAPTURE_LIMIT = 16 * 1024 * 1024
_CONDA_TOOLS = {"conda", "mamba", "micromamba"}
_NON_INTERPRETER_TARGETS = {"--target", "-t", "--prefix", "--root", "--user", "--system"}
_ENV_OVERRIDE = re.compile(r"(?:PATH|VIRTUAL_ENV|PYTHON\w*|CONDA_\w+|MAMBA_ROOT_PREFIX|UV_PYTHON\w*|PIP_TARGET|PIP_PREFIX)\+?=")
_REDACTED_URL_USERINFO = re.compile(r"(?<=://)\*\*\*@")
_PYTHON_TOOL = re.compile(r"(?:python|pip)(?:3(?:\.\d+)?)?")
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
    safe_location = _REDACTED_URL_USERINFO.sub("", redact_urls(where))
    return f"{manifest['agent_choice']['prompt']}\n\nInstall the product {safe_location}."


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
    prompt = fixed_prompt(manifest, session.channel) if session.channel else manifest["agent_choice"]["prompt"]
    try:
        out.mkdir(parents=True)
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
    activity = model_activity(trace) or (adapter.trace_format == "text" and proc.ok and bool(trace.answer))
    metered: dict[str, Any] = {
        "cost_usd": trace.cost_usd, "tokens_in": trace.input_tokens, "tokens_out": trace.output_tokens,
        "turns": trace.num_turns, "model_activity": activity, "agent_exit": proc.returncode,
    }
    secrets = [*(v for k, v in route_env.items() if _SECRET_NAME.search(k)),
               *(v for k, v in os.environ.items() if _SECRET_NAME.search(k))]
    try:
        (out / "transcript.jsonl").write_text(redact_urls(redact(proc.stdout, secrets)), encoding="utf-8", errors="replace")
    except OSError:
        return {**metered, "status": "INCONCLUSIVE", "reason": "runner could not save the transcript"}
    metered["transcript"] = f"{out.name}/transcript.jsonl"
    if proc.returncode in {126, 127} or proc.truncated or not model_activity(trace):
        return {**metered, "status": "INCONCLUSIVE", "reason": "agent did not run or its output was cut"}
    try:
        reason = unavailable_reason(proc, trace, install_session=True)
        if reason is None and trace.is_error:
            reason = "agent session ended on an error before a confirmed install"
        scored = score(manifest, session, trace, [workspace, home], runner, unavailable=reason)
    except OSError:
        return {**metered, "status": "INCONCLUSIVE", "reason": "runner could not check the installed environment"}
    if scored.get("command") is not None:
        scored["command"] = redact_urls(redact(scored["command"], secrets))
    return {**metered, **scored}


def commands(trace: Transcript) -> list[str]:
    return [str(e.get("text") or "") for e in trace.events
            if e.get("kind") == "command" and e.get("rc") == 0 and not e.get("denied")]


def said_source(answer: str) -> str:
    """Where the agent says it learned the install command: llms.txt, PyPI page, docs, search, else memory."""
    return next((name for name, rx in _SOURCES if re.search(rx, answer or "", re.I)), "memory")


def score(manifest: dict[str, Any], session: Session, trace: Transcript, roots: list[Path],
          runner: process.Runner, *, unavailable: str | None = None) -> dict[str, Any]:
    """The channel the agent used, its judgement, and the golden path in the env it left."""
    scripts = commands(trace)
    packages = list(manifest["agent_choice"]["packages"])
    found = install.detect_channel(scripts, packages, manifest=manifest, confirmed=True)
    if found["command"] is None:
        if unavailable:
            return {"status": "INCONCLUSIVE", "reason": unavailable}
        # An individual invocation can show a possible install even when the
        # enclosing shell event does not establish whether it succeeded.
        parts = [part.text for script in scripts for part in split_script(unwrap_shell(script))]
        if install.detect_channel(parts, packages, manifest=manifest)["command"] is not None:
            return {"status": "INCONCLUSIVE", "reason": "the product install's exit status was not confirmed"}
    elif found["channel"] is None:
        return {"status": "INCONCLUSIVE", "reason": "could not identify the product install channel",
                "channel": None, "command": found["command"], "channels_seen": found["all"]}
    python = _install_python(found["command"], scripts, roots)
    golden = _golden(manifest, found["channel"], roots[0], python, runner)
    row = {"channel": found["channel"], "command": found["command"], "channels_seen": found["all"],
           "source": said_source(trace.answer), "judgement": install.judge_choice(manifest, found["channel"]),
           "golden": golden["status"], **({"golden_reason": golden["reason"]} if "reason" in golden else {})}
    if session.channel is None:
        return {**row, "status": "SCORED"}
    if found["channel"] != session.channel:
        return {**row, "status": "FAIL", "reason": f"asked for {session.channel}, agent installed from {found['channel']}"}
    return {**row, "status": golden["status"], **({"reason": golden["reason"]} if "reason" in golden else {})}


def _golden(manifest: dict[str, Any], channel: str | None, workspace: Path, python: Path | None,
            runner: process.Runner) -> dict[str, Any]:
    os_name = install.host_os()
    profiles = [p for p in manifest.get("profiles") or [] if (p.get("channel") or "pypi") == channel]
    paths = [path for preferred_os in (os_name, None) for profile in profiles
             if (profile.get("os") or None) == preferred_os and (path := profile.get("golden_path"))
             and path.get("run") and path.get("success")]
    if not paths:
        return {"status": "INCONCLUSIVE", "reason": f"no golden_path for {channel or 'unknown channel'} on {os_name}"}
    # The first path this command runs; when none is, the first one gives the reason.
    golden = next((path for path in paths if not unsupported(path)), paths[0])
    if not_run := unsupported(golden):
        return {"status": "INCONCLUSIVE", "reason": not_run}
    if python is None:
        return {"status": "INCONCLUSIVE", "reason": "could not identify the Python environment used for the install"}
    return install.golden_check(python, golden, workspace, runner=runner)


def _option(args: list[str], *names: str) -> str | None:
    values = [value for flag, value in command_arguments(args, set(names)) if flag]
    return values[-1] if values else None


def _session_path(value: str, roots: list[Path], cwd: Path | None) -> Path | None:
    if not value or any(char in value for char in "$`*?"):
        return None
    path = Path(value)
    if value.startswith("~/") and len(roots) > 1:
        path = roots[1] / value[2:]
    if not path.is_absolute():
        if cwd is None:
            return None
        path = cwd / path
    resolved = path.parent.resolve() / path.name
    if any(resolved.is_relative_to(root.resolve()) for root in roots):
        return resolved
    return None


def _conda_python(tool: str, args: list[str], roots: list[Path], cwd: Path | None) -> Path | None:
    prefix = _option(args, "-p", "--prefix")
    if prefix is not None:
        env = _session_path(prefix, roots, cwd)
        return install.env_python(env, "conda") if env and (env / "conda-meta").is_dir() else None
    name = _option(args, "-n", "--name")
    if not name or Path(name).name != name or name in {".", ".."}:
        return None
    root = _option(args, *MAMBA_ROOT_OPTIONS) if tool in {"mamba", "micromamba"} else None
    if root is not None:
        env_root = _session_path(root, roots, cwd)
        if env_root is None:
            return None
        # The session sets CONDA_ENVS_PATH. Mamba checks it first even with an explicit root.
        bases = [roots[1] / "conda-envs"] if len(roots) > 1 else []
        bases.append(env_root / "envs")
        return next((install.env_python(base / name, "conda") for base in bases
                     if (base / name / "conda-meta").is_dir()), None)
    else:
        bases = [roots[1] / "conda-envs", roots[1] / "mamba" / "envs"] if len(roots) > 1 else []
    paths = [install.env_python(base / name, "conda") for base in bases
             if (base / name / "conda-meta").is_dir()]
    return paths[0] if len(paths) == 1 else None


def _tool(path: str) -> str:
    return Path(path).name.lower().removesuffix(".exe")


def _changes_active_environment(tool: str, args: list[str]) -> bool:
    return tool in {"export", "unset"} and any(word.partition("=")[0] not in install.INDEX_ENV for word in args)


def _install_context(command: str, scripts: list[str], roots: list[Path]) -> tuple[Path | None, Path | None]:
    """Identify a literal working directory and venv before the matched invocation."""
    cwd: Path | None = roots[0]
    active: Path | None = roots[0] / ".venv"
    matched: tuple[Path | None, Path | None] = (None, None)
    for script in scripts:
        preceding = ""
        start = cwd, active
        parts = split_script(unwrap_shell(script))
        completed = set(install.completed_parts(parts))
        for part in parts:
            if part.text == command and part in completed:
                matched = cwd, active
            words = install.command_words(part.text)
            if not words:
                continue
            tool, *args = words
            certain = part.after == "&&" and preceding in {"", "&&"} and not part.in_subshell
            if tool in {"source", "."}:
                venv = _session_path(args[0], roots, cwd) if len(args) == 1 and certain else None
                active = venv.parent.parent if venv is not None and venv.name == "activate" else None
                if active is None:
                    cwd = None
            elif tool in {"cd", "pushd", "popd", "eval"}:
                cwd = _session_path(args[0], roots, cwd) if tool == "cd" and len(args) == 1 and certain else None
            elif (tool == "deactivate" or _changes_active_environment(tool, args)
                  or any(word.startswith(("PATH=", "VIRTUAL_ENV=", "CONDA_PREFIX=")) for word in words)
                  or (tool in _CONDA_TOOLS and args[:1] in (["activate"], ["deactivate"]))):
                active = None
            preceding = part.after
        # Tool calls can use a new shell or retain the last one. Only retain a
        # default when the choice of shell cannot affect the binding.
        cwd = cwd if cwd == start[0] else None
        active = active if active == start[1] else None
    return matched


def _pip_python(executable: str, tool: str, args: list[str], roots: list[Path],
                cwd: Path | None, active: Path | None) -> Path | None:
    if any(flag for flag, _ in command_arguments(args, _NON_INTERPRETER_TARGETS)):
        return None
    override = _option(args, "--python", "-p") if tool == "uv" else _option(args, "--python")
    if override is not None:
        target = _session_path(override, roots, cwd)
        if target is not None and (target / "pyvenv.cfg").is_file():
            return install.env_python(target, "pip")
        return target
    if tool != "uv" and Path(executable).name != executable:
        path = _session_path(executable, roots, cwd)
        if path is not None and not tool.startswith("python"):
            return path.with_name("python.exe" if os.name == "nt" else "python")
        return path
    return install.env_python(active, "pip") if active is not None else None


def _project_python(tool: str, args: list[str], prefixes: list[str], workspace: Path,
                    cwd: Path | None, active: Path | None) -> Path | None:
    """Bind a plain project add only when the project's local venv is identifiable."""
    supported = {"--dev", "--editable", "-e"}
    if tool == "uv":
        supported.add("--active")
    if cwd is None or active is None or any(word.startswith("-") and word not in supported for word in args):
        return None
    if any(word.startswith(("UV_", "POETRY_")) for word in prefixes):
        return None
    # A nested project can be a uv workspace member using the parent environment.
    projects = [path for path in (cwd, *cwd.parents) if path.is_relative_to(workspace)
                and (path / "pyproject.toml").is_file()]
    if not projects or (tool == "uv" and len(projects) != 1):
        return None
    env = active if tool == "uv" and "--active" in args else projects[0] / ".venv"
    # Poetry may reuse an already active environment instead of the project's .venv.
    if (tool == "poetry" and active != env) or not (env / "pyvenv.cfg").is_file():
        return None
    return install.env_python(env, "pip")


def _install_python(command: str | None, scripts: list[str], roots: list[Path]) -> Path | None:
    if command is None:
        return None
    prefixes, words = install.invocation_words(command)
    if not words or any(word == "sudo" or _ENV_OVERRIDE.match(word) for word in prefixes):
        return None
    executable, *args = words
    cwd, active = _install_context(command, scripts, roots)
    tool = _tool(executable)
    if tool in _CONDA_TOOLS:
        target = _conda_python(tool, args, roots, cwd)
    elif tool in {"uv", "poetry"} and args[:1] == ["add"]:
        target = _project_python(tool, args[1:], prefixes, roots[0], cwd, active)
    elif (tool == "uv" and args[:1] == ["pip"]) or _PYTHON_TOOL.fullmatch(tool):
        target = _pip_python(executable, tool, args, roots, cwd, active)
    else:
        return None
    if target is None or not _tool(target.name).startswith("python") or not target.is_file():
        return None
    target = target.parent.resolve() / target.name
    if not any(target.is_relative_to(root.resolve()) for root in roots):
        return None
    return target if any(candidate.parent.resolve() == target.parent for candidate in agent_pythons(roots)) else None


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
