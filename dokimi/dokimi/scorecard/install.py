# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""AI-Ready action 1, Install group: install channels, channel coverage and agent choice.

A port of the AI-Ready scanner's ``channels.py`` (intel-sandbox/napetrov, ``ai-ready/scanner``); the
manifest format and field names are the scanner's. Channel coverage is free; agent runs are in ``install_agents``.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from dokimi import process
from dokimi.agent_run.checker import SYSTEM_ENV
from dokimi.eval.binary_stats import wilson_interval
from dokimi.files import InputError
from dokimi.harnesses.network_policy import redact as redact_url_credentials
from dokimi.repos.shell_redirects import masked, without_redirects
from dokimi.repos.shell_split import Part, split_script
from dokimi.repos.shell_walk import unwrap_shell
from dokimi.repos.shell_words import ASSIGN, PIP, program_name

BUILTIN: dict[str, dict[str, Any]] = {
    "pypi": {"kind": "pip"},
    "conda-forge": {"kind": "conda", "channel": "conda-forge"},
}
KINDS = frozenset({"pip", "conda"})
RANK = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2}
JUDGEMENTS = ("yes", "acceptable", "no", "none")
_CHANNEL_ID = re.compile(r"[A-Za-z0-9_.-]+")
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
    install = manifest.get("install", {})
    if install is None:
        install = {}
    if not isinstance(install, dict):
        return ["install must be a map"]
    channels = install.get("channels", {})
    if channels is None:
        channels = {}
    if not isinstance(channels, dict):
        return ["install.channels must be a map with channel IDs as keys"]
    if any(not isinstance(cid, str) or not _CHANNEL_ID.fullmatch(cid) for cid in channels):
        return ["install.channels channel IDs must use ASCII letters, digits, '.', '_' or '-'"]
    errors = [*_channel_errors(channels), *_profile_errors(manifest)]
    recommended = install.get("recommended")
    if recommended is not None and not isinstance(recommended, str):
        errors.append("install.recommended must be a channel name")
    elif recommended and recommended not in _known(manifest):
        errors.append(f"install.recommended '{recommended}' is not a known channel ({', '.join(sorted(_known(manifest)))})")
    if install.get("acceptable") is not None and not _names(install["acceptable"]):
        errors.append("install.acceptable must be a list of channel names")
    return [*errors, *_choice_errors(manifest)]


def _name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(_name(item) for item in value)


def _channel_errors(channels: dict[str, Any]) -> list[str]:
    errors = []
    for cid, spec in channels.items():
        path = f"install.channels.{cid}"
        kind = spec.get("kind") if isinstance(spec, dict) else None
        if not isinstance(kind, str) or kind not in KINDS:
            errors.append(f"{path}.kind must be one of {sorted(KINDS)}")
            continue
        if kind == "conda" and not _name(spec.get("channel")):
            errors.append(f"{path}: conda channel needs 'channel' as a string")
        if spec.get("index_url") is not None and not isinstance(spec["index_url"], str):
            errors.append(f"{path}.index_url must be a string")
        for field in ("extra_channels", "extra_index_urls"):
            if field in spec and not _names(spec[field]):
                errors.append(f"{path}.{field} must be a list of strings")
        if "strict" in spec and not isinstance(spec["strict"], bool):
            errors.append(f"{path}.strict must be true or false")
        if cid in BUILTIN:
            errors.append(f"{path}: '{cid}' is built in; give a redefined channel its own id")
    return errors


def _profile_errors(manifest: dict[str, Any]) -> list[str]:
    profiles = manifest.get("profiles")
    if profiles is None:
        return []
    if not isinstance(profiles, list):
        return ["profiles must be a list"]
    errors = []
    known = _known(manifest)
    for i, profile in enumerate(profiles):
        path = f"profiles[{i}]"
        if not isinstance(profile, dict) or not _name(profile.get("id")):
            errors.append(f"{path} needs a string id")
            continue
        channel = profile.get("channel")
        if channel is not None and not isinstance(channel, str):
            errors.append(f"{path}.channel must be a channel name")
        elif channel and channel not in known:
            errors.append(f"{path}.channel '{channel}' is not in install.channels")
        if "badge" in profile and not isinstance(profile["badge"], bool):
            errors.append(f"{path}.badge must be true or false")
        if profile.get("os") is not None and not isinstance(profile["os"], str):
            errors.append(f"{path}.os must be a string")
        if profile.get("python") is not None and type(profile["python"]) not in (str, int, float):
            errors.append(f"{path}.python must be a version")
        errors.extend(_golden_errors(profile.get("golden_path"), f"{path}.golden_path"))
    return errors


def _golden_errors(golden: Any, path: str) -> list[str]:
    if golden is None:
        return []
    if not isinstance(golden, dict):
        return [f"{path} must be a map"]
    errors = [f"{path}.{field} must be a string" for field in ("run", "success")
              if golden.get(field) is not None and not isinstance(golden[field], str)]
    if golden.get("install") is not None and not _names(golden["install"]):
        errors.append(f"{path}.install must be a list of package names")
    return errors


def _choice_errors(manifest: dict[str, Any]) -> list[str]:
    choice = manifest.get("agent_choice")
    if choice is None:
        return []
    if not isinstance(choice, dict):
        return ["agent_choice must be a map"]
    errors = []
    prompt = choice.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        errors.append("agent_choice.prompt must be a nonempty string")
    repeats = choice.get("repeats")
    if repeats is not None and (type(repeats) is not int or repeats <= 0):
        errors.append("agent_choice.repeats must be a positive integer")
    if choice.get("os") is not None and not _names(choice["os"]):
        errors.append("agent_choice.os must be a list of OS names")
    packages = choice.get("packages")
    if not packages or not _names(packages):
        errors.append("agent_choice.packages (names the detector looks for in install commands) must be a list of names")
    if isinstance(prompt, str) and prompt:
        hits = prompt_hints(manifest, prompt)
        if hits:
            labels = {"configured URL" if "://" in hint else hint for hint in hits}
            errors.append(f"agent_choice.prompt names a channel ({', '.join(sorted(labels))}): the run must not hint one")
    return errors


def prompt_hints(manifest: dict[str, Any], prompt: str) -> list[str]:
    """Channel ids, package managers and index words the prompt names (it must name none)."""
    words = _known(manifest) | {
        "pip", "pip3", "pipx", "conda", "mamba", "micromamba", "uv", "poetry", "apt", "apt-get", "yum",
        "dnf", "docker", "podman", "brew", "spack", "vcpkg", "conan", "nuget", "Install-Package", "git clone",
        "index-url", "-i", "-c", "--channel", "--index-url", "--extra-index-url", "--index", "--default-index",
    }
    for spec in ((manifest.get("install") or {}).get("channels") or {}).values():
        if not isinstance(spec, dict):
            continue
        for field in ("channel", "index_url"):
            if _name(spec.get(field)):
                words.add(spec[field].rstrip("/"))
        for field in ("extra_channels", "extra_index_urls"):
            if _names(spec.get(field)):
                words.update(word.rstrip("/") for word in spec[field])
    words.discard("")
    return [w for w in sorted(words) if re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", prompt, re.I)]


# ----------------------------------------------------------------------------- channels


def resolve(manifest: dict[str, Any], name: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Channel spec for a profile's ``channel`` (default pypi). Returns (spec, error)."""
    name = name or "pypi"
    spec = ((manifest.get("install") or {}).get("channels") or {}).get(name) or BUILTIN.get(name)
    if not spec:
        return None, f"channel '{name}' is not in install.channels and is not built in ({', '.join(BUILTIN)})"
    return {**spec, "id": name}, None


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
    return " && ".join(" ".join(redact_url_credentials(word) for word in cmd) for cmd in cmds)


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
_CONDA_CHANNEL = {"-c", "--channel"}
_PIP_INDEX = {"-i", "--index-url", "--extra-index-url", "--index", "--default-index"}
_PIP_LINKS = {"-f", "--find-links"}
_PIP_INDEX_ENV = {"PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_NO_INDEX", "PIP_FIND_LINKS"}
_UV_INDEX_ENV = {"UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_EXTRA_INDEX_URL", "UV_INDEX", "UV_NO_INDEX", "UV_FIND_LINKS"}
INDEX_ENV = frozenset(_PIP_INDEX_ENV | _UV_INDEX_ENV)
_CONDA_MANAGERS = {"conda", "mamba", "micromamba"}
MAMBA_ROOT_OPTIONS = {"-r", "--root-prefix"}
_CONDA_VALUES = _CONDA_CHANNEL | {"-n", "--name", "-p", "--prefix", "-f", "--file", "--platform",
                                  "--solver", "--repodata-fn"}
_PIP_VALUES = _PIP_INDEX | _PIP_LINKS | {"--prefix", "--python", "--target", "-t", "--root",
    "-r", "--requirement", "-c", "--constraint", "-e", "--editable", "--platform",
    "--python-version", "--abi", "--implementation", "--src", "--cache-dir", "--log", "--proxy", "--retries",
    "--timeout", "--cert", "--client-cert", "--trusted-host", "--config-settings", "-C", "--group", "--report",
    "--upgrade-strategy", "--progress-bar", "--keyring-provider", "--no-binary", "--only-binary", "--exists-action",
    "--use-feature", "--use-deprecated", "--build-constraint", "--root-user-action", "--requirements-from-script",
    "--refresh-package", "--uploaded-prior-to", "--resume-retries"}
_UV_VALUES = _PIP_VALUES | {"-p", "--requirements", "--constraints", "-b", "--build-constraints",
    "--overrides", "--excludes", "--extra", "--python-platform", "--torch-backend", "--index-strategy",
    "-P", "--upgrade-package", "--upgrade-group", "--resolution", "--prerelease", "--fork-strategy",
    "--exclude-newer", "--exclude-newer-package", "--no-sources-package", "--reinstall-package",
    "--link-mode", "--config-setting", "--config-settings-package", "--no-build-isolation-package",
    "--color", "--allow-insecure-host", "--directory", "--project", "--config-file",
    "-m", "--marker", "--optional", "--bounds", "--rev", "--tag", "--branch", "--package", "--script",
    "--no-install-package", "--no-build-package", "--no-binary-package"}
_POETRY_VALUES = {"-C", "--directory", "-P", "--project", "-G", "--group", "-E", "--extras", "-s", "--source",
                  "--python", "--platform"}
_PIPX_VALUES = {"--python", "--pip-args", "--index-url", "--suffix", "--backend"}
_PACKAGE_PREFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
_UNKNOWN_CHANNEL = ""  # a product install with no attributable channel still supersedes earlier installs


def classify(cmd: str) -> str | None:
    """Channel id one shell command installs from, or None. No package filter (see detect_channel)."""
    prefixes, argv = invocation_words(cmd)
    words = _install_words(argv)
    kind = _classify_words(words)
    if kind in {"conda-default", "pypi"}:
        return _environment_channel(kind, words, {}, None, _index_assignments(prefixes)) or None
    return kind


def command_words(cmd: str) -> list[str]:
    """Split one shell invocation into literal words, keeping Windows path separators."""
    lexer = shlex.shlex(cmd, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if os.name == "nt":
        lexer.escape = ""
    try:
        return list(lexer)
    except ValueError:
        return []


def invocation_words(cmd: str) -> tuple[list[str], list[str]]:
    """The leading assignments and wrappers, and the command and its arguments."""
    words = command_words(without_redirects(cmd))
    start = next((i for i, word in enumerate(words)
                  if word not in {"sudo", "command", "env"} and not ASSIGN.match(word)), len(words))
    return words[:start], words[start:]


def _install_words(words: list[str]) -> list[str]:
    if not words:
        return []
    name = program_name(words[0])
    if re.fullmatch(r"python[\d.]*", name) and words[1:3] == ["-m", "pip"]:
        return words[2:]
    return [name, *words[1:]]


def _classify_words(words: list[str]) -> str | None:
    if words and words[0] in _CONDA_MANAGERS:
        return "conda-default"
    if words and (words[0] in {"pipx", "uv", "poetry"} or PIP.fullmatch(words[0])):
        return "pypi"
    cmd = " ".join(words)
    return next((cid for cid, rx in _PATTERNS if re.match(rx, cmd, re.I)), None)


def command_arguments(words: list[str], value_flags: set[str]) -> list[tuple[str, str]]:
    """Positional words (empty flag) and the values of options we recognize."""
    return [(flag, value) for flag, value in _arguments(words, value_flags) if value is not None]


def _arguments(words: list[str], value_flags: set[str]) -> Iterator[tuple[str, str | None]]:
    """Positional words, options with values, and flags with no value."""
    rest = iter(words)
    for word in rest:
        if word == "--":
            yield from (("", remaining) for remaining in rest)
            return
        flag, eq, value = word.partition("=")
        if not eq and len(flag) > 2 and flag[:2] in value_flags:
            flag, eq, value = flag[:2], "=", flag[2:]
        if flag in value_flags:
            yield flag, value if eq else next(rest, "")
        else:
            yield (flag, None) if word.startswith("-") else ("", word)


def _package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).casefold()


def _repo_name(operand: str) -> str:
    path = operand.split("://", 1)[-1].replace("\\", "/").rstrip("/")
    if "@" in path.rsplit("/", 1)[-1]:
        path = path.rsplit("@", 1)[0]
    name = re.split(r"[/:]", path)[-1].split("#", 1)[0]
    return _package_name(name.removesuffix(".git"))


def _product_checkout(words: list[str], packages: set[str]) -> bool:
    if len(words) >= 2 and program_name(words[0]) == "git" and words[1] == "clone":
        args = command_arguments(words[2:], {"--branch", "-b", "--depth", "--origin", "-o", "--config", "-c",
                                              "--filter", "--reference", "--reference-if-able", "--shallow-since"})
        repo = next((value for flag, value in args if not flag), "")
        return _repo_name(repo) in packages
    return False


def _linked_source(word: str, names: set[str]) -> bool:
    return (word.startswith(("git+", "./", "../", "/", ".\\", "..\\")) or bool(re.match(r"^[A-Za-z]:[\\/]", word))) \
        and _repo_name(word) in names


def _origin(value: str) -> tuple[str, str, str]:
    """Compare a channel name or URL without its trailing slash or URL credentials."""
    try:
        url = urlsplit(value)
    except ValueError:
        return "", "", value
    if not url.netloc:
        return "", "", value.rstrip("/").casefold()
    return url.scheme, url.netloc.rsplit("@", 1)[-1].casefold(), url.path.rstrip("/")


def _manifest_channel(kind: str, values: list[str], manifest: dict[str, Any]) -> str | None:
    channels = (manifest.get("install") or {}).get("channels") or {}
    origins = {}
    for cid, spec in channels.items():
        if spec["kind"] != kind:
            continue
        configured = ([spec["channel"]] if kind == "conda" else
                      [spec.get("index_url"), *spec.get("extra_index_urls", [])])
        for value in filter(None, configured):
            origins[_origin(value)] = cid
    return next((origins[key] for value in values if (key := _origin(value)) in origins), None)


def _target_package(word: str, names: set[str] | None) -> bool:
    package = _PACKAGE_PREFIX.match(word.split("::", 1)[-1])
    return bool(package and (names is None or _package_name(package[0]) in names))


def _declared_channel(kind: str, value: str, manifest: dict[str, Any]) -> str:
    if matched := _manifest_channel(kind, [value], manifest):
        return matched
    _, host, path = _origin(value)
    if kind == "conda" and not host:
        return {"defaults": "conda-default", "conda-forge": "conda-forge", "intel": "intel-conda"}.get(path, _UNKNOWN_CHANNEL)
    hostname = host.partition(":")[0]
    if kind == "conda" and hostname == "conda.anaconda.org" and path == "/conda-forge":
        return "conda-forge"
    if kind == "pip" and hostname == "pypi.org" and path == "/simple":
        return "pypi"
    if hostname.endswith(".intel.com") or hostname == "intel.com":
        return "intel-conda" if kind == "conda" else "intel-pypi"
    return _UNKNOWN_CHANNEL


def _package_channel(channel: str, selected: list[str], explicit: list[str], manifest: dict[str, Any]) -> str:
    if channel == "conda-default":
        qualified = [word.split("::", 1)[0] for word in selected if "::" in word]
        values = qualified or explicit[:1]
        kind = "conda"
    else:
        if any("@" in word for word in selected):
            return _UNKNOWN_CHANNEL
        values = explicit
        kind = "pip"
    choices = {_declared_channel(kind, value, manifest) for value in values}
    return next(iter(choices)) if len(choices) == 1 else _UNKNOWN_CHANNEL if choices else channel


def _pip_indexes(args: list[tuple[str, str]], variables: dict[str, str | None], program: str) -> list[str]:
    values = [value for flag, value in args if flag in _PIP_INDEX]
    prefix = "UV" if program == "uv" else "PIP"
    flags = {flag for flag, _ in args}
    default_index = next((name for name in ("UV_DEFAULT_INDEX", "UV_INDEX_URL") if name in variables), "UV_DEFAULT_INDEX")
    source_vars = [(default_index if program == "uv" else "PIP_INDEX_URL", {"-i", "--index-url", "--default-index"}),
                   (f"{prefix}_EXTRA_INDEX_URL", {"--extra-index-url"})]
    if program == "uv":
        source_vars.append(("UV_INDEX", {"--index"}))
    for name, overriding_flags in source_vars:
        if name in variables and not flags & overriding_flags:
            value = variables[name]
            values.extend(value.split() if value is not None else [_UNKNOWN_CHANNEL])
    if flags & _PIP_LINKS or variables.get(f"{prefix}_FIND_LINKS", "") != "":
        values.append(_UNKNOWN_CHANNEL)
    return values


def _environment_channel(channel: str, words: list[str], manifest: dict[str, Any], names: set[str] | None,
                         variables: dict[str, str | None]) -> str | None:
    conda = channel == "conda-default"
    program = words[0]
    options = _CONDA_VALUES if conda else {"uv": _UV_VALUES, "poetry": _POETRY_VALUES,
                                            "pipx": _PIPX_VALUES}.get(program, _PIP_VALUES)
    if program in {"mamba", "micromamba"}:
        options = options | MAMBA_ROOT_OPTIONS
    parsed = list(_arguments(words[1:], options))
    verb = next((value for flag, value in parsed if not flag), None)
    if program == "uv" and verb == "add":
        # These switches take values for uv pip install, but are boolean for uv add.
        parsed = list(_arguments(words[1:], options - {"--editable", "--no-binary"}))
    flags = {flag for flag, value in parsed if value is None}
    previews = {"conda-default": {"-d", "--download-only"}, "uv": {"--no-sync"}, "poetry": {"--lock"}}
    no_install = {"-h", "--help", "--dry-run", "--version"} | previews.get(channel if conda else program, set())
    if flags & no_install or ("--only-deps" in flags and PIP.fullmatch(program)):
        return None
    positional = [value for flag, value in parsed if not flag and value is not None]
    verbs = {"install", "create"} if conda else {"add"} if program in {"uv", "poetry"} else {"install"}
    if program == "uv" and positional[:1] == ["pip"]:
        positional, verbs = positional[1:], {"install"}
    if not positional or positional[0] not in verbs:
        return None
    if program == "poetry" or "--isolated" in flags:
        variables = {}
    if program == "poetry" and any(flag in {"-s", "--source"} for flag, _ in parsed):
        return _UNKNOWN_CHANNEL if any(_target_package(value, names) for value in positional[1:]) else None
    operands = positional[1:]
    args = [(flag, value) for flag, value in parsed if flag and value is not None]
    source_flags = _CONDA_CHANNEL if conda else _PIP_INDEX
    sources = [*operands, *(value for flag, value in args if flag in {"-e", "--editable"})]
    if not conda and names is not None and any(_linked_source(value, names) for value in sources):
        return "source"
    selected = [value for value in operands if _target_package(value, names)]
    if names is not None and not selected:
        return None
    if not conda and ("--no-index" in flags or _pip_no_index(variables, program)):
        return _UNKNOWN_CHANNEL
    explicit = [value for flag, value in args if flag in source_flags] if conda else _pip_indexes(args, variables, program)
    return _package_channel(channel, selected, explicit, manifest)


def _pip_no_index(variables: dict[str, str | None], program: str) -> bool:
    value = variables.get("UV_NO_INDEX" if program == "uv" else "PIP_NO_INDEX", "")
    return value is None or value.casefold() in {"1", "true", "yes", "on", "y", "t"}


def _index_assignments(words: list[str]) -> dict[str, str | None]:
    """Index variables as written in the shell event. Unknown expansions carry no origin evidence."""
    values: dict[str, str | None] = {}
    for word in words:
        name, equals, value = word.partition("=")
        if name in INDEX_ENV:
            values[name] = value if equals and not re.search(r"[$`]", value) else None
    return values


def completed_parts(parts: list[Part]) -> list[Part]:
    """Foreground invocations confirmed by the exit status of a successful shell event."""
    if not parts or parts[-1].after == "&":
        return []
    boundary = next((i for i in range(len(parts) - 2, -1, -1) if parts[i].after in {";", "&"}), -1)
    final_chain = parts[boundary + 1:]
    if any(part.after == "||" for part in final_chain):
        return []
    return [part for part in final_chain if not part.in_subshell and not re.search(r"(?<!>)\|", masked(part.text))]


def _install_parts(parts: list[Part], confirmed: bool) -> Iterator[Part]:
    """Shell invocations whose attribution does not depend on which side of an `||` chain ran."""
    if confirmed:
        yield from completed_parts(parts)
        return
    start = 0
    for end, part in enumerate(parts):
        if part.after not in {"&&", "||"}:
            chain = parts[start:end + 1]
            if all(item.after != "||" for item in chain):
                yield from chain
            start = end + 1


def _script_invocations(script: str, confirmed: bool) -> Iterator[tuple[str, list[str], dict[str, str | None]]]:
    parts = split_script(unwrap_shell(script))
    included = {id(part) for part in _install_parts(parts, confirmed)}
    exported: dict[str, str | None] = {}
    previous = ""
    for part in parts:
        prefixes, argv = invocation_words(part.text)
        if not part.in_subshell and part.after != "&" and not re.search(r"(?<!>)\|", masked(part.text)):
            action = argv[0] if argv and not prefixes else None
            if action in {"export", "unset"} or not argv:
                words = argv[1:] if argv else [word for word in prefixes if word.partition("=")[0] in exported]
                certain = previous not in {"&&", "||"} or (confirmed and id(part) in included)
                values = _index_assignments(words)
                for name, value in values.items():
                    if action == "unset" and certain:
                        exported.pop(name, None)
                    else:
                        exported[name] = value if certain else None
        if id(part) in included:
            yield part.text, argv, {**exported, **_index_assignments(prefixes)}
        previous = part.after


def detect_channel(commands: list[str], packages: list[str], *, manifest: dict[str, Any] | None = None,
                   confirmed: bool = False) -> dict[str, Any]:
    """Which channel installed one of ``packages``, from the agent's commands (in order).

    Only invocations that install a product package or name a linked checkout count, so ``pip install numpy``
    before ``conda install -c conda-forge scikit-learn-intelex`` reports conda-forge. Returns
    {"channel": id|None, "command": str|None, "all": [ids in order]}. For successful events,
    ``confirmed`` restricts detection to invocations whose status is established by the shell exit code.
    """
    source_names = {_package_name(p) for p in packages}
    hits = []
    for script in commands:
        for invocation, argv, variables in _script_invocations(script, confirmed):
            words = _install_words(argv)
            cid = _classify_words(words)
            if _product_checkout(words, source_names):
                cid = "source"
            elif cid is not None and cid in {"conda-default", "pypi"}:
                cid = _environment_channel(cid, words, manifest or {}, source_names, variables)
            elif cid == "source" or not _other_package(cid, words[2:], source_names):
                cid = None
            if cid is not None:
                hits.append((cid, invocation))
    if not hits:
        return {"channel": None, "command": None, "all": []}
    return {"channel": hits[-1][0] or None, "command": hits[-1][1], "all": [cid for cid, _ in hits if cid]}


def _other_package(channel: str | None, operands: list[str], names: set[str]) -> bool:
    if channel == _CONTAINER:
        return any(_repo_name(word.rsplit("/", 1)[-1].split(":", 1)[0]) in names
                   for word in operands if not word.startswith("-"))
    return any(_target_package(word, names) for word in operands if not word.startswith("-"))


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
    return redact_url_credentials("\n".join(text.strip().splitlines()[-lines:]))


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
