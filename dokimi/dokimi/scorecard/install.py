# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""AI-Ready action 1, Install group: install channels, channel coverage and agent choice.

A port of the AI-Ready scanner's ``channels.py`` (intel-sandbox/napetrov, ``ai-ready/scanner``); the
manifest format and field names are the scanner's. Channel coverage is free; agent runs are in ``install_agents``.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from dokimi import process
from dokimi.agent_run.checker import SYSTEM_ENV
from dokimi.eval.binary_stats import wilson_interval
from dokimi.files import InputError

BUILTIN: dict[str, dict[str, Any]] = {
    "pypi": {"kind": "pip"},
    "conda-forge": {"kind": "conda", "channel": "conda-forge"},
}
KINDS = frozenset({"pip", "conda"})
RANK = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2}
JUDGEMENTS = ("yes", "acceptable", "no", "none")
# Names a package manager or index needs from the host: the conda root and caches, uv's cache.
_TOOL_ENV = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "MAMBA_ROOT_PREFIX", "CONDA_PKGS_DIRS",
             "CONDARC", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "PIP_CACHE_DIR")
_ENV_ERROR = re.compile(
    r"proxy\s*error|connecttimeout|connection (?:refused|timed out|broken|reset)|certificate verify failed|"
    r"temporary failure in name resolution|could not resolve host|network is unreachable|failed to resolve|"
    r"no space left on device|disk quota exceeded|http (?:000|5\d\d)",
    re.I,
)


# ----------------------------------------------------------------------------- manifest


def load_manifest(path: Path) -> dict[str, Any]:
    """Read a scanner manifest (YAML) and refuse one this command cannot run."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from None
    except (yaml.YAMLError, RecursionError) as exc:
        raise InputError(f"{path}: not valid YAML: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("product"), str):
        raise InputError(f"{path}: a manifest is a mapping with a 'product' name")
    errors = validate(data)
    if errors:
        raise InputError(f"{path}: " + "; ".join(errors))
    return data


def _known(manifest: dict[str, Any]) -> set[str]:
    return set((manifest.get("install") or {}).get("channels") or {}) | set(BUILTIN)


def validate(manifest: dict[str, Any]) -> list[str]:
    """The errors of the scanner's install check (``schema._check_install``), its warnings left out."""
    install = manifest.get("install") or {}
    channels = install.get("channels") or {}
    if not isinstance(channels, dict):
        return ["install.channels must be a map: id -> {kind, ...}"]
    errors = [*_channel_errors(channels), *_profile_errors(manifest)]
    recommended = install.get("recommended")
    if recommended and recommended not in _known(manifest):
        errors.append(f"install.recommended '{recommended}' is not a known channel ({', '.join(sorted(_known(manifest)))})")
    return [*errors, *_choice_errors(manifest)]


def _channel_errors(channels: dict[str, Any]) -> list[str]:
    errors = []
    for cid, spec in channels.items():
        if not isinstance(spec, dict) or spec.get("kind") not in KINDS:
            errors.append(f"install.channels.{cid}.kind must be one of {sorted(KINDS)}")
        elif spec["kind"] == "conda" and not spec.get("channel"):
            errors.append(f"install.channels.{cid}: conda channel needs 'channel'")
        if cid in BUILTIN:
            errors.append(f"install.channels.{cid}: '{cid}' is built in; give a redefined channel its own id")
    return errors


def _profile_errors(manifest: dict[str, Any]) -> list[str]:
    errors = []
    for i, profile in enumerate(manifest.get("profiles") or []):
        if not isinstance(profile, dict) or not profile.get("id"):
            errors.append(f"profiles[{i}] needs an id")
            continue
        if profile.get("channel") and profile["channel"] not in _known(manifest):
            errors.append(f"profiles[{i}].channel '{profile['channel']}' is not in install.channels")
        if "badge" in profile and not isinstance(profile["badge"], bool):
            errors.append(f"profiles[{i}].badge must be true or false")
    return errors


def _choice_errors(manifest: dict[str, Any]) -> list[str]:
    choice = manifest.get("agent_choice")
    if not choice:
        return []
    errors = []
    if not choice.get("prompt"):
        errors.append("agent_choice.prompt is required")
    packages = choice.get("packages")
    if not isinstance(packages, list) or not packages or not all(isinstance(p, str) and p for p in packages):
        errors.append("agent_choice.packages (names the detector looks for in install commands) must be a list of names")
    if choice.get("prompt"):
        hits = prompt_hints(manifest, str(choice["prompt"]))
        if hits:
            errors.append(f"agent_choice.prompt names a channel ({', '.join(hits)}): the run must not hint one")
    return errors


def prompt_hints(manifest: dict[str, Any], prompt: str) -> list[str]:
    """Channel ids, package managers and index words the prompt names (it must name none)."""
    words = _known(manifest) | {"pip", "conda", "pypi", "index-url", "-c "}
    return [w for w in sorted(words) if re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", prompt, re.I)]


# ----------------------------------------------------------------------------- channels


def resolve(manifest: dict[str, Any], name: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Channel spec for a profile's ``channel`` (default pypi). Returns (spec, error)."""
    name = name or "pypi"
    spec = ((manifest.get("install") or {}).get("channels") or {}).get(name) or BUILTIN.get(name)
    if not spec:
        return None, f"channel '{name}' is not in install.channels and is not built in ({', '.join(BUILTIN)})"
    return {"id": name, **spec}, None


def conda_tool() -> str | None:
    return next((tool for tool in ("micromamba", "mamba", "conda") if shutil.which(tool)), None)


def env_python(env: Path, kind: str) -> Path:
    if kind == "conda":
        return env / ("python.exe" if os.name == "nt" else "bin/python")
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def install_cmds(spec: dict[str, Any], env: Path, python: str, packages: list[str]) -> list[list[str]]:
    """Commands that create the env and install the packages (pip: create, then install; conda: one create)."""
    if spec["kind"] == "pip":
        index: list[str] = []
        if spec.get("index_url"):
            index += ["--index-url", spec["index_url"]]
        for url in spec.get("extra_index_urls", []):
            index += ["--extra-index-url", url]
        # --no-config: a uv.toml in the cwd or the user's config must not replace the channel's index.
        return [["uv", "venv", "--no-config", "-q", "-p", str(python), str(env)],
                ["uv", "pip", "install", "--no-config", "-q", "-p", str(env_python(env, "pip")), *index, *packages]]
    channels: list[str] = []
    for channel in [spec["channel"], *spec.get("extra_channels", [])]:
        channels += ["-c", channel]
    override = ["--override-channels"] if spec.get("strict", True) else []
    # No -q: micromamba on Windows then prints nothing, not even the error the record should show.
    return [[conda_tool() or "conda", "create", "-y", "-p", str(env), *override, *channels, f"python={python}", *packages]]


def shell_line(cmds: list[list[str]]) -> str:
    return " && ".join(" ".join(c) for c in cmds)


def tool_env(extra: dict[str, str] | None = None) -> process.Env:
    return process.Env.only((*SYSTEM_ENV, *_TOOL_ENV), {"PIP_NO_INPUT": "1", "PYTHONNOUSERSITE": "1", **(extra or {})})


def missing_tool(spec: dict[str, Any]) -> str | None:
    """Why this host cannot install through the channel, or None."""
    if spec["kind"] == "conda" and not conda_tool():
        return "no conda, mamba or micromamba on this host"
    if spec["kind"] == "pip" and not shutil.which("uv"):
        return "no uv on this host"
    return None


def create(spec: dict[str, Any], env: Path, python: str, packages: list[str], *,
           runner: process.Runner = process.run, timeout: float = 1200) -> tuple[Path | None, int | None, str, str]:
    """Create env and install. Returns (python_path, rc, log, cmd_line); rc None = the host can't do this channel."""
    reason = missing_tool(spec)
    if reason:
        return None, None, reason, ""
    cmds = install_cmds(spec, env, python, packages)
    log = ""
    for cmd in cmds:
        done = runner(cmd, timeout=timeout, env=tool_env())
        log += done.stdout + done.stderr
        if not done.ok:
            return env_python(env, spec["kind"]), done.returncode, log, shell_line(cmds)
    return env_python(env, spec["kind"]), 0, log, shell_line(cmds)


# ----------------------------------------------------------------------------- agent choice: which channel did it use

_CONTAINER = "docker"  # a channel id in the record, not an argv
_PATTERNS = [  # (channel id, regex over one shell command); first match per command wins
    ("intel-conda", r"\b(conda|mamba|micromamba)\b.*\b(install|create)\b.*(-c|--channel)[ =]?\S*software\.repos\.intel\.com"),
    ("intel-conda", r"\b(conda|mamba|micromamba)\b.*\b(install|create)\b.*(-c|--channel)[ =]?intel\b"),
    ("conda-forge", r"\b(conda|mamba|micromamba)\b.*\b(install|create)\b.*(-c|--channel)[ =]?conda-forge\b"),
    ("conda-default", r"\b(conda|mamba|micromamba)\b.*\b(install|create)\b"),
    ("intel-pypi", r"\bpip3?\b.*\binstall\b.*--(extra-)?index-url[ =]?\S*(intel\.com|software\.repos\.intel)"),
    ("pypi", r"\b(pip3?|uv\s+pip|pipx|poetry\s+add|uv\s+add)\b.*\b(install|add)\b"),
    ("apt", r"\bapt(-get)?\s+install\b"),
    ("yum", r"\b(yum|dnf)\s+install\b"),
    (_CONTAINER, r"\b(docker|podman)\s+(pull|run)\b"),
    ("brew", r"\bbrew\s+install\b"),
    ("spack", r"\bspack\s+(install|add)\b"),
    ("vcpkg", r"\bvcpkg\s+install\b"),
    ("conan", r"\bconan\s+install\b"),
    ("nuget", r"\b(nuget\s+install|dotnet\s+add\s+package|Install-Package)\b"),
    ("source", r"\b(git\s+clone|python\s+setup\.py\s+(install|develop)|pip3?\s+install\s+(-e\s+)?\.)"),
]


def classify(cmd: str) -> str | None:
    """Channel id one shell command installs from, or None. No package filter (see detect_channel)."""
    return next((cid for cid, rx in _PATTERNS if re.search(rx, cmd, re.I)), None)


def detect_channel(commands: list[str], packages: list[str]) -> dict[str, Any]:
    """Which channel installed one of ``packages``, from the agent's commands (in order).

    Only commands that mention a product package (or build from source) count, so ``pip install numpy``
    before ``conda install -c conda-forge scikit-learn-intelex`` reports conda-forge. Returns
    {"channel": id|None, "command": str|None, "all": [ids in order]}.
    """
    pk = re.compile("|".join(re.escape(p) for p in packages), re.I) if packages else None
    hits = []
    for cmd in commands:
        for cid, rx in _PATTERNS:
            if re.search(rx, cmd, re.I) and (cid == "source" or (pk and pk.search(cmd))):
                hits.append((cid, cmd))
                break
    if not hits:
        return {"channel": None, "command": None, "all": []}
    return {"channel": hits[-1][0], "command": hits[-1][1], "all": [h[0] for h in hits]}


def judge_choice(manifest: dict[str, Any], channel: str | None) -> str:
    """matches_recommended for one agent-choice run: yes | acceptable | no | none."""
    install = manifest.get("install") or {}
    if channel is None:
        return "none"
    if channel == install.get("recommended"):
        return "yes"
    if channel in (install.get("acceptable") or []):
        return "acceptable"
    return "no"


# ----------------------------------------------------------------------------- channel coverage


def host_os() -> str:
    return "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else "linux"


def in_badge(profile: dict[str, Any]) -> bool:
    return profile.get("badge", True) is not False


def select_profiles(manifest: dict[str, Any], ids: list[str] | None) -> list[dict[str, Any]]:
    profiles = [p for p in manifest.get("profiles") or [] if not ids or p["id"] in ids]
    unknown = sorted(set(ids or []) - {p["id"] for p in profiles})
    if unknown:
        raise InputError(f"no profile named {', '.join(unknown)} in the manifest")
    return profiles


def plan_profile(manifest: dict[str, Any], profile: dict[str, Any], env: Path) -> dict[str, Any]:
    """The record skeleton and the commands one profile would run, nothing executed."""
    spec, error = resolve(manifest, profile.get("channel"))
    golden = profile.get("golden_path") or {}
    row: dict[str, Any] = {"profile": profile["id"], "os": profile.get("os"), "channel": (spec or {}).get("id"),
                           "badge": in_badge(profile)}
    if error or spec is None:
        return {**row, "status": "FAIL", "reason": error}
    if not golden.get("install") or not golden.get("run") or not golden.get("success"):
        return {**row, "status": "INCONCLUSIVE", "reason": "profile has no golden_path install, run and success"}
    packages = [str(p) for p in golden["install"]]
    return {**row, "spec": spec, "packages": packages,
            "command": shell_line(install_cmds(spec, env, str(profile.get("python") or "3.12"), packages))}


def run_profile(manifest: dict[str, Any], profile: dict[str, Any], *, os_name: str,
                runner: process.Runner = process.run, timeout: float = 1200) -> dict[str, Any]:
    """Install one profile through its channel into a clean env and run its golden path."""
    with tempfile.TemporaryDirectory(prefix="dokimi-install-", ignore_cleanup_errors=True) as tmp:
        row = plan_profile(manifest, profile, Path(tmp) / "env")
        if "spec" not in row:
            return row
        spec = row.pop("spec")
        packages = row.pop("packages")
        if profile.get("os") and profile["os"] != os_name:
            return {**row, "status": "INCONCLUSIVE", "reason": f"profile is for {profile['os']}, host is {os_name}"}
        python, rc, log, _ = create(spec, Path(tmp) / "env", str(profile.get("python") or "3.12"), packages,
                                    runner=runner, timeout=timeout)
        if rc is None or python is None:
            return {**row, "status": "INCONCLUSIVE", "reason": log}
        if rc:
            return {**row, **_install_failure(log)}
        return {**row, **golden_check(python, profile["golden_path"], Path(tmp), runner=runner)}


def _install_failure(log: str) -> dict[str, Any]:
    if _ENV_ERROR.search(log):
        return {"status": "INCONCLUSIVE", "reason": "install hit a network or disk error", "log_tail": _tail(log)}
    return {"status": "FAIL", "reason": "install through the channel failed", "log_tail": _tail(log)}


def golden_check(python: Path, golden: dict[str, Any], cwd: Path, *, runner: process.Runner = process.run,
                 timeout: float = 600) -> dict[str, Any]:
    """PASS when the golden path completes successfully and prints its success text."""
    done = runner([str(python), "-c", str(golden["run"])], cwd=cwd, timeout=timeout, env=tool_env())
    output = done.stdout + done.stderr
    if done.ok and str(golden["success"]) in output:
        return {"status": "PASS"}
    if _ENV_ERROR.search(output):
        return {"status": "INCONCLUSIVE", "reason": "golden path hit a network or disk error", "log_tail": _tail(output)}
    if done.timed_out:
        reason = "golden path timed out"
    elif not done.ok:
        reason = f"golden path failed with exit {done.returncode}"
    else:
        reason = f"success text {golden['success']!r} not in the output"
    return {"status": "FAIL", "reason": reason, "log_tail": _tail(output)}


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def worst(rows: list[dict[str, Any]]) -> str:
    """The Install badge: the worst status of the ``badge: true`` profiles (INCONCLUSIVE with none)."""
    graded = [r["status"] for r in rows if r.get("badge", True)]
    return max(graded, key=RANK.__getitem__) if graded else "INCONCLUSIVE"


def channel_findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``INST-<channel>-<n>`` for each failing profile; a ``badge: false`` one never counts."""
    findings: list[dict[str, Any]] = []
    for row in rows:
        if row["status"] != "FAIL":
            continue
        channel = row.get("channel") or "unknown"
        n = 1 + sum(1 for f in findings if f["channel"] == channel)
        findings.append({"id": f"INST-{channel}-{n}", "action": 1, "level": 1, "channel": channel,
                         "profile": row["profile"], "counts": row.get("badge", True),
                         "severity": "blocker" if row.get("badge", True) else "minor",
                         "symptom": row.get("reason", ""), "repro": row.get("command", ""),
                         "owner": "packaging"})
    return findings


# ----------------------------------------------------------------------------- agent choice summary


def choice_summary(manifest: dict[str, Any], runs: list[dict[str, Any]],
                   coverage: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Distribution of the channels agents picked, with Wilson intervals, and the CHOICE-RISK flag."""
    scored = [r for r in runs if r.get("status") != "INCONCLUSIVE"]
    n = len(scored)
    counts: dict[str, int] = {}
    for run in scored:
        key = run.get("channel") or "none"
        counts[key] = counts.get(key, 0) + 1
    distribution = {k: {"n": v, "share": round(v / n, 4), "ci95": list(wilson_interval(v, n))}
                    for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))}
    judgements = {j: sum(1 for r in scored if r.get("judgement") == j) for j in JUDGEMENTS}
    top = [k for k, v in counts.items() if v == max(counts.values())] if counts else []
    reasons = _risk_reasons(manifest, top, coverage or [])
    passes = sum(1 for r in scored if r.get("golden") == "PASS")
    return {"runs": len(runs), "scored": n, "distribution": distribution, "judgements": judgements,
            "golden_pass": {"n": passes, "ci95": list(wilson_interval(passes, n))}, "top": sorted(top),
            "recommended": (manifest.get("install") or {}).get("recommended"),
            "choice_risk": bool(reasons), "reasons": reasons,
            "findings": [{"id": f"INST-CHOICE-{i}", "action": 1, "level": 1, "severity": "major", "symptom": r,
                          "owner": "docs or listing"} for i, r in enumerate(reasons, 1)]}


def _risk_reasons(manifest: dict[str, Any], top: list[str], coverage: list[dict[str, Any]]) -> list[str]:
    reasons = []
    failing = {r["channel"] for r in coverage if r["status"] == "FAIL" and r.get("badge", True)}
    for channel in sorted(top):
        judged = judge_choice(manifest, None if channel == "none" else channel)
        if judged not in ("yes", "acceptable"):
            reasons.append(f"agents most often chose {channel}, which is not recommended or acceptable ({judged})")
        elif channel in failing:
            reasons.append(f"agents most often chose {channel}, whose profile fails the golden path")
    return reasons
