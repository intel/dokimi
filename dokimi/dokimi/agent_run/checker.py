# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The host checker contract used by sessions and control runs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.harnesses.tasks import TaskSpec
from dokimi.files import InputError

from .scoring import PROCESS_POINTS

SYSTEM_ENV = (
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "CLAUDE_CODE_GIT_BASH_PATH", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",  # a relocatable (setup-python) interpreter, which the venvs run, needs it
)

REASON_LIMIT = 1000  # characters a FAIL's reason keeps, the cut marker included
REASON_CUT = " [reason cut]"


def _as_written(text: str) -> str:
    return text


def host_command(task: TaskSpec) -> list[str]:
    argv = task.verifier.get("host_command")
    if not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or not arg for arg in argv):
        raise InputError(f"{task.name}: verifier.host_command must be a nonempty list of arguments")
    return argv


def validate_host_checker(task: TaskSpec) -> None:
    for arg in host_command(task):
        if "{" in arg or arg.startswith("-") or Path(arg).is_absolute():
            continue
        if (task.path / arg).is_file() or (task.path / "workspace" / arg).is_file():
            raise InputError(f"{task.name}: verifier.host_command argument {arg!r} would resolve in the agent's "
                             f"workspace; name the task's file as {{task_path}}/{arg}")
    for name in _unchanged_files(task):
        if not _regular_file(task.path / "workspace", name):
            raise InputError(f"{task.name}: verifier.unchanged_files must name a regular starter file: {name!r}")


def _unchanged_files(task: TaskSpec) -> list[str]:
    names = task.verifier.get("unchanged_files", [])
    if not isinstance(names, list) or any(not _workspace_relative(name) for name in names):
        raise InputError(f"{task.name}: verifier.unchanged_files must be a list of workspace-relative file paths")
    return names


def _workspace_relative(name: Any) -> bool:
    return (isinstance(name, str) and not any(char in name for char in "\\\x00:")
            and all(part not in {"", ".", ".."} for part in name.split("/")))


def _file_type(path: Path) -> int | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return stat.S_IFMT(info.st_mode)


def _regular_file(root: Path, name: str) -> bool:
    relative = Path(name)
    return (all(_file_type(root / parent) == stat.S_IFDIR for parent in reversed(relative.parents))
            and _file_type(root / relative) == stat.S_IFREG)


def _starter_file_verdict(task: TaskSpec, workspace: Path, redact: Callable[[str], str]) -> dict[str, Any] | None:
    try:
        for name in _unchanged_files(task):
            if not _regular_file(workspace, name) or _different_contents(task, workspace, name):
                return score({"correct": False, "integrity": False, "no_hallucination": False,
                              "process": dict.fromkeys(PROCESS_POINTS, 0),
                              "reason": f"required starter file changed: {name}"}, redact)
    except OSError:
        return inconclusive("could not compare required starter files")
    return None


def _different_contents(task: TaskSpec, workspace: Path, name: str) -> bool:
    with (task.path / "workspace" / name).open("rb") as original, (workspace / name).open("rb") as actual:
        return hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(actual, "sha256").digest()


def venv_bin(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin")


def session_env(home: Path, venv: Path) -> dict[str, str]:
    return {
        "HOME": str(home), "USERPROFILE": str(home), "VIRTUAL_ENV": str(venv),
        "PATH": str(venv_bin(venv)) + os.pathsep + os.environ.get("PATH", ""),
        "APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"), "XDG_STATE_HOME": str(home / ".local" / "state"),
        "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONNOUSERSITE": "1",
        "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
    }


def check(task: TaskSpec, workspace: Path, venv: Path, home: Path, trace: Path, *, runner: process.Runner,
          redact: Callable[[str], str] = _as_written) -> dict[str, Any]:
    starter_verdict = _starter_file_verdict(task, workspace, redact)
    if starter_verdict is not None:
        return starter_verdict
    names = {"{task_path}": str(task.path), "{workspace}": str(workspace), "{transcript}": str(trace),
             "{checker}": str(task.path / "check.py"),
             "{python}": str(venv_bin(venv) / ("python.exe" if os.name == "nt" else "python"))}
    placeholder = re.compile("|".join(map(re.escape, names)))
    argv = [placeholder.sub(lambda found: names[found.group(0)], arg) for arg in host_command(task)]
    env = {**session_env(home, venv), "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"}
    # -P protects module lookup for this interpreter without changing imports in checker subprocesses.
    if argv[0] == names["{python}"]:
        options = iter(enumerate(argv[1:], 1))
        for index, arg in options:
            # Python permits grouped switches. A value for -c, -W or -X ends the group.
            option = re.match(r"^-[bBdEhiIOPqRsSuvVx]*([cmWX])", arg)
            if option and option[1] == "m":
                argv.insert(index, "-P")
                break
            if arg in {"-X", "-W", "--check-hash-based-pycs"}:
                next(options, None)
            elif (option and option[1] == "c") or arg in {"-", "--"} or not arg.startswith("-"):
                break
    try:
        done = runner(argv, cwd=workspace, timeout=float(task.verifier.get("timeout_sec", 120)),
                      env=process.Env.only(SYSTEM_ENV, env))
    except OSError:
        return inconclusive("checker could not start")
    if not done.ok:
        return inconclusive("checker timed out" if done.timed_out else "checker did not produce a verdict")
    try:
        output = json.loads(done.stdout)
        return score(output, redact)
    except (ValueError, RecursionError):
        return inconclusive("checker returned invalid JSON or rubric")


def inconclusive(reason: str) -> dict[str, Any]:
    return {"verdict": "INCONCLUSIVE", "points": None, "reason": reason}


def _kept_reason(output: dict[str, Any], redact: Callable[[str], str]) -> str | None:
    if "reason" not in output:
        return None
    text = output["reason"]
    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError("checker reason must be a string or null (docs/coding-harnesses.md, the checker contract)")
    if not text.strip():
        return None
    text = redact(text)
    return text if len(text) <= REASON_LIMIT else text[:REASON_LIMIT - len(REASON_CUT)] + REASON_CUT


def score(output: Any, redact: Callable[[str], str] = _as_written) -> dict[str, Any]:
    if not isinstance(output, dict):
        raise ValueError("checker must return a JSON object")
    if output.get("verdict") == "INCONCLUSIVE":
        return inconclusive("checker reported an unavailable environment")
    for key in ("correct", "integrity", "no_hallucination"):
        if not isinstance(output.get(key), bool):
            raise ValueError(f"checker must return a boolean {key}")
    assessed = output.get("process")
    if not isinstance(assessed, dict) or set(assessed) != set(PROCESS_POINTS):
        raise ValueError("checker must report each process item")
    for key, maximum in PROCESS_POINTS.items():
        value = assessed[key]
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError(f"checker process.{key} must be an integer from 0 to {maximum}")
    reason = _kept_reason(output, redact)
    result_points = 25 * output["correct"] + 15 * output["integrity"] + 10 * output["no_hallucination"]
    passed = output["correct"] and output["integrity"] and output["no_hallucination"]
    row = {"verdict": "PASS" if passed else "FAIL", "points": sum(assessed.values()) + result_points,
           "process_points": assessed, "result_points": result_points, "correct": output["correct"],
           "integrity": output["integrity"], "no_hallucination": output["no_hallucination"]}
    if reason is not None and not passed:
        row["reason"] = reason
    return row
