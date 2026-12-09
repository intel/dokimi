# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Harness profiles (harness_profile.v1): how to invoke, isolate and read one agent CLI.

A profile is data, not code. ``invoke`` is an argv template, and every element
becomes exactly one argument after placeholder substitution, so a prompt with
quotes or spaces never passes through a shell. The element ``"{tools}"`` is
replaced by the argument list of the selected tool mode, or by its
``delegation`` override when subagents are turned off, followed, in the ``all``
tool mode only, by the ``args_if_present`` arguments of each named workspace
file that exists. The child process
gets a scrubbed environment: only ``env_allow`` names are inherited, then
``env_set`` is applied, then ``config_dir_env`` points at a per-run directory
so the user's own settings and memory cannot leak into a run.
"""

from __future__ import annotations

import json

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from dokimi import process
from dokimi.artifacts import schema_errors
from dokimi.files import InputError
from dokimi.process_io import joined_pairs
from dokimi.repos.login_carry import copy_login, isolation, login_env_names

PROFILE_DIR = Path(__file__).resolve().parent / "profiles"
PLACEHOLDERS = frozenset({"bin", "prompt", "model", "max_turns", "budget"})
CONFIG_PLACEHOLDERS = frozenset({"config_dir", "support_dir"})
TOOLS_ELEMENT = "{tools}"
DELEGATION_MODES = ("native", "none")  # native: the agent may start subagents; none: it cannot
_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

class ProfileError(ValueError):
    """A harness profile that cannot be loaded or used."""


class ConfigDirError(InputError):
    """A config file would hold a directory name that is not UTF-8: a usage error, refused before any spend.

    An ``InputError``, not a ``ProfileError``: ``repo reach`` and ``repo skill-reach`` let it reach the CLI,
    which prints the message and exits 2, while a ``ProfileError`` they catch ends as exit 1."""


@dataclass(frozen=True)
class HarnessProfile:
    name: str
    bin: str
    version_cmd: tuple[str, ...]
    invoke: tuple[str, ...]
    tools: dict[str, tuple[str, ...]]
    trace: str
    config_dir_env: str | None = None
    env_allow: tuple[str, ...] = ()
    env_set: dict[str, str] = field(default_factory=dict)
    egress: tuple[str, ...] = ()
    endpoint_env: str | None = None
    guidance: dict[str, Any] = field(default_factory=dict)
    skills: dict[str, Any] = field(default_factory=dict)  # declared skill dirs; verified only by `repo skill-reach`
    bridge: dict[str, str] | None = None
    overlay: str | None = None  # the agent name of its AGENTS.<overlay>.md (guidance:overlay, repos/overlays.py)
    prompt_suffix: str = ""
    config_files: dict[str, str] = field(default_factory=dict)
    bin_companions: tuple[str, ...] = ()  # files beside the executable that it needs; mounted next to it
    native_prompt: bool = False  # the harness's own prompt (a native review mode); the task prompt is not passed
    answer_format: str | None = None  # answers.convert_answer applies it before grading
    delegation: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    args_if_present: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # where a run pre-approves external @imports (repo reach --approve-external-imports, repos/reach_held.py)
    external_import_approval: dict[str, Any] | None = None
    path: str = "<profile>"
    carry_login: bool = False  # set by --carry-login (repos/login_carry.py), never by the YAML

    @property
    def guidance_names(self) -> tuple[str, ...]:
        """File names the harness is declared to load (verified only by the reach probe)."""
        return tuple(self.guidance.get("names") or ())

    @property
    def import_max_depth(self) -> int | None:
        """Hops the harness follows ``@`` imports (``guidance.import_max_depth``); None: unlimited."""
        depth = self.guidance.get("import_max_depth")
        return int(depth) if depth is not None else None

    @property
    def guidance_max_bytes(self) -> int | None:
        """The size past which the harness cuts a guidance file (``guidance.max_bytes``); None: no limit declared."""
        limit = self.guidance.get("max_bytes")
        return int(limit) if limit is not None else None

    @property
    def reads_claude_rules(self) -> bool:
        """Whether the harness reads ``.claude/rules/**/*.md`` (``guidance.claude_rules``)."""
        return bool(self.guidance.get("claude_rules"))

    @property
    def follows_imports(self) -> bool:
        """The harness declares an ``@`` import syntax (``guidance.imports`` not null); budget follows imports only then."""
        return self.guidance.get("imports") is not None

    @property
    def shadow_file(self) -> str | None:
        """A file the harness loads by convention that turns the other guidance of its directory off
        (``guidance.shadow_file``); ``repo reach --scenarios shadow`` writes it. None: the profile declares none."""
        name = self.guidance.get("shadow_file")
        return str(name) if name else None

    @property
    def claude_displaces_agents(self) -> bool:
        """A root CLAUDE* turns every AGENTS.md off, a nested one its own directory's (``guidance.claude_displaces_agents``)."""
        return self.guidance.get("claude_displaces_agents") is True

    def applied_args(self, tools: str, present: frozenset[str]) -> list[str]:
        """The ``args_if_present`` names :meth:`argv` adds: those in ``present``, in the ``all`` tool mode only."""
        if tools != "all":  # --tools does not limit MCP tools: only here is the repo's MCP config part of the arm
            return []
        return sorted(present & self.args_if_present.keys())

    def argv(
        self,
        *,
        prompt: str,
        model: str,
        tools: str = "none",
        max_turns: int = 4,
        budget_usd: float = 0.25,
        bin_path: str | None = None,
        delegation: str = "native",
        present: frozenset[str] = frozenset(),
    ) -> list[str]:
        """The command line for one run, without a shell; ``present`` names the workspace files that exist."""
        tool_args = self.tool_args(tools, delegation)
        values = {
            "bin": bin_path or self.bin,
            "prompt": prompt,
            "model": model,
            "max_turns": str(max_turns),
            "budget": f"{budget_usd:g}",
        }
        out: list[str] = []
        for element in self.invoke:
            if element == TOOLS_ELEMENT:
                out.extend(tool_args)
                for name in self.applied_args(tools, present):
                    out.extend(self.args_if_present[name])
            else:
                out.append(_substitute(element, values))
        return out

    def tool_args(self, tools: str, delegation: str = "native") -> tuple[str, ...]:
        """What ``{tools}`` becomes: the tool mode's arguments, or its ``delegation`` override."""
        if tools not in self.tools:
            raise ProfileError(f"{self.path}: tool mode {tools!r} is not defined "
                               f"(have: {', '.join(sorted(self.tools))})")
        if delegation == "native":
            return self.tools[tools]
        if delegation not in DELEGATION_MODES:
            raise ProfileError(f"unknown delegation mode {delegation!r} (known: {', '.join(DELEGATION_MODES)})")
        if delegation not in self.delegation:
            raise ProfileError(f"{self.path}: declares no `delegation: {delegation}`, so a run cannot be "
                               "kept from starting subagents")
        listed = self.delegation[delegation]
        if tools not in listed:  # an allow-list: no silent fallback to the native arguments
            raise ProfileError(f"{self.path}: `delegation: {delegation}` lists no arguments for tool mode "
                               f"{tools!r} (lists: {', '.join(sorted(listed)) or 'none'}); list every mode "
                               "it may run with")
        return listed[tools]

    def effective_delegation(self, tools: str, delegation: str = "native") -> str:
        """The delegation whose arguments the command line gets: ``native`` when the profile's arguments for
        ``delegation`` are the native ones (the tool mode never starts subagents anyway)."""
        if delegation != "native" and self.tool_args(tools, delegation) == self.tools[tools]:
            return "native"
        return delegation

    @property
    def isolation(self) -> dict[str, Any]:
        """What of the operator's own the run carries: nothing, or their login and none of their settings."""
        return isolation(self)

    def prompt(self, task_prompt: str) -> str:
        """The task prompt as the agent gets it: with ``prompt_suffix`` after a blank line."""
        return f"{task_prompt}\n\n{self.prompt_suffix}" if self.prompt_suffix else task_prompt

    def check_config_values(self, values: dict[str, str]) -> None:
        """Raise ConfigDirError for a value that a config file names and no file can hold; writes nothing, so a dry
        run makes the check ``write_config`` makes."""
        for name, content in self.config_files.items():
            _refuse_unencodable_value(self.path, name, content, values)

    def write_config(self, config_dir: Path, values: dict[str, str]) -> list[str]:
        """Write ``config_files`` into ``config_dir``; ``values`` fills {config_dir} and {support_dir}."""
        self.check_config_values(values)
        config_dir.mkdir(parents=True, exist_ok=True)
        for name, content in self.config_files.items():
            text = joined_pairs(_substitute(content, values))  # a YAML "😀" escape loads as two code points
            (config_dir / name).write_text(text, encoding="utf-8", errors="strict")
        copy_login(self, config_dir)  # nothing unless --carry-login: then the login file alone
        return sorted(self.config_files)

    def version_argv(self, bin_path: str | None = None) -> list[str]:
        values = {"bin": bin_path or self.bin}
        return [_substitute(element, values) for element in self.version_cmd]

    def env(self, config_dir: Path) -> process.Env:
        """The child environment: allow-listed names, then env_set, then the config dir."""
        values = dict(self.env_set)
        if self.config_dir_env:
            values[self.config_dir_env] = str(config_dir)
        return process.Env.only(self.forwarded, values)

    @property
    def forwarded(self) -> tuple[str, ...]:
        """The names taken from the parent: ``env_allow``, and with --carry-login the login variables."""
        return tuple(dict.fromkeys(self.env_allow + login_env_names(self)))

    def version(self, env: process.Env, bin_path: str | None = None, timeout: int = 60,
                runner: process.Runner = process.run) -> str:
        """Run ``version_cmd`` and return the first x.y.z it prints (or the raw output)."""
        argv = self.version_argv(bin_path)
        try:
            proc = runner(argv, env=env, timeout=timeout)
        except OSError as exc:
            raise ProfileError(f"{self.name}: cannot run {argv[0]!r}: {exc}") from exc
        if proc.timed_out:
            raise ProfileError(f"{self.name}: cannot run {argv[0]!r}: timed out after {timeout}s")
        text = (proc.stdout or proc.stderr).strip()
        if proc.returncode != 0:
            raise ProfileError(f"{self.name}: {' '.join(argv)} exited {proc.returncode}: {text[:200]}")
        match = _VERSION_RE.search(text)
        return match.group(0) if match else text.splitlines()[0] if text else "unknown"


def builtin_profiles() -> list[str]:
    return sorted(p.stem for p in PROFILE_DIR.glob("*.yaml"))


def load_profile(name_or_path: str | Path) -> HarnessProfile:
    """Load a built-in profile by name, or a profile YAML file by path."""
    text = str(name_or_path)
    path = Path(text)
    if not path.is_file():
        builtin = PROFILE_DIR / f"{text}.yaml"
        if "/" in text or not builtin.is_file():
            raise ProfileError(f"no harness profile {text!r} (built-in: {', '.join(builtin_profiles())})")
        path = builtin
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ProfileError(f"{path}: not valid YAML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"{path}: cannot read: {exc}") from exc
    except (ValueError, RecursionError) as exc:  # a date such as 2026-99-99, 4300+ digits, deep `[`
        raise ProfileError(f"{path}: not valid YAML: {exc}") from exc
    return parse_profile(raw, str(path))


def _check_config_placeholders(raw: dict[str, Any], path: str) -> None:
    """A config file of the profile is a plain file name and uses only the placeholders a config file may."""
    for name, content in (raw.get("config_files") or {}).items():
        if name in (".", ".."):  # the schema's name pattern allows them; v1 is not tightened in place
            raise ProfileError(f"{path}: config_files/{name} is not a plain file name")
        unknown = set(_PLACEHOLDER_RE.findall(content)) - CONFIG_PLACEHOLDERS
        if unknown:
            raise ProfileError(f"{path}: config_files/{name} uses unknown placeholder(s) {sorted(unknown)}")
        try:  # docs/repo-evaluation-contract.md, the profile-refusal sentence (#1617)
            joined_pairs(content).encode("utf-8", errors="strict")  # a "😀" pair is one character
        except UnicodeEncodeError as exc:  # a "\ud800" escape: the file could not be written as UTF-8
            raise ProfileError(f"{path}: config_files/{name} is not valid UTF-8 text (a lone surrogate)") from exc


def _check_tools_element(raw: dict[str, Any], path: str) -> None:
    if raw["invoke"].count(TOOLS_ELEMENT) != 1:
        raise ProfileError(f"{path}: invoke must have exactly one {TOOLS_ELEMENT} element")


def _check_overlay(raw: dict[str, Any], path: str) -> None:
    overlay = raw.get("overlay")
    if overlay is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(overlay)):  # fullmatch: `$` takes "\n"
        raise ProfileError(f"{path}: overlay {overlay!r} is not an agent name (lower case, digits, dashes)")


def _check_approval_gate(raw: dict[str, Any], path: str) -> None:
    """``external_import_approval`` is written into the per-run config dir: the harness must be pointed there
    (``config_dir_env``), and no folder on the approval file's path may be one of the ``config_files``."""
    gate = raw.get("external_import_approval")
    if not gate:
        return
    if not raw.get("config_dir_env"):
        raise ProfileError(f"{path}: external_import_approval needs config_dir_env, or the harness never reads the "
                           "approval written into the per-run config dir")
    names = {name.casefold(): name for name in raw.get("config_files") or {}}  # one file on a case-insensitive disk
    shared = (raw.get("config_files") or {}).get(names.get(gate["file"].casefold(), gate["file"]))
    if shared is not None:  # the approval is merged into it: it must be a JSON object already
        try:
            ok = isinstance(json.loads(_substitute(shared, {"config_dir": "", "support_dir": ""})), dict)
        except ValueError:
            ok = False
        if not ok:
            raise ProfileError(f"{path}: config_files {gate['file']!r} is also external_import_approval.file, so it "
                               "must be a JSON object the approval can be merged into")
    folders = gate["file"].split("/")[:-1]
    clash = [f for i in range(len(folders)) if (f := "/".join(folders[:i + 1])).casefold() in names]
    if clash:
        raise ProfileError(f"{path}: external_import_approval.file {gate['file']!r} lies under {clash[0]!r}, "
                           "which config_files writes as a file")


def parse_profile(raw: Any, path: str = "<profile>") -> HarnessProfile:
    errors = schema_errors("harness_profile.v1", raw)
    if errors:
        raise ProfileError(f"{path}: " + "; ".join(errors))
    for key in ("invoke", "version_cmd"):
        for element in raw[key]:
            if element == TOOLS_ELEMENT:
                if key == "version_cmd":
                    raise ProfileError(f"{path}: version_cmd cannot use {TOOLS_ELEMENT}")
                continue
            unknown = set(_PLACEHOLDER_RE.findall(element)) - (PLACEHOLDERS if key == "invoke" else {"bin"})
            if unknown:
                raise ProfileError(f"{path}: {key} uses unknown placeholder(s) {sorted(unknown)}")
    _check_config_placeholders(raw, path)
    passes_prompt = any("{prompt}" in element for element in raw["invoke"])
    if raw.get("native_prompt"):
        if passes_prompt:
            raise ProfileError(f"{path}: native_prompt runs the harness's own prompt; invoke cannot pass {{prompt}}")
        if raw.get("prompt_suffix"):
            raise ProfileError(f"{path}: native_prompt runs the harness's own prompt; prompt_suffix cannot be added")
    elif not passes_prompt:
        raise ProfileError(f"{path}: invoke never passes {{prompt}} (set native_prompt for a harness that "
                           "uses its own)")
    _check_tools_element(raw, path)
    _check_overlay(raw, path)
    _check_approval_gate(raw, path)
    return HarnessProfile(
        name=raw["name"],
        bin=raw["bin"],
        version_cmd=tuple(raw["version_cmd"]),
        invoke=tuple(raw["invoke"]),
        tools={mode: tuple(args) for mode, args in raw["tools"].items()},
        trace=raw["trace"],
        config_dir_env=raw.get("config_dir_env"),
        env_allow=tuple(raw.get("env_allow") or ()),
        env_set=dict(raw.get("env_set") or {}),
        egress=tuple(raw.get("egress") or ()),
        endpoint_env=raw.get("endpoint_env"),
        guidance=dict(raw.get("guidance") or {}),
        skills=dict(raw.get("skills") or {}),
        bridge=raw.get("bridge"),
        overlay=raw.get("overlay"),
        prompt_suffix=raw.get("prompt_suffix") or "",
        config_files=dict(raw.get("config_files") or {}),
        bin_companions=tuple(raw.get("bin_companions") or ()),
        native_prompt=bool(raw.get("native_prompt")),
        answer_format=raw.get("answer_format"),
        delegation={mode: {t: tuple(args) for t, args in by_tools.items()}
                    for mode, by_tools in (raw.get("delegation") or {}).items()},
        args_if_present={name: tuple(args) for name, args in (raw.get("args_if_present") or {}).items()},
        external_import_approval=raw.get("external_import_approval"),
        path=path,
    )


def _substitute(element: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), element)


def _refuse_unencodable_value(path: str, name: str, content: str, values: dict[str, str]) -> None:
    """The profile's text was checked when it loaded; a value it names (the config dir, from ``--work-dir``) may
    still hold a lone surrogate, a name that is not UTF-8. docs/repo-evaluation-contract.md, the profile-refusal sentence."""
    for key in dict.fromkeys(_PLACEHOLDER_RE.findall(content)):
        try:
            values.get(key, "").encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            fix = ("pass a --work-dir whose name is valid UTF-8" if key == "config_dir"
                   else "the framework's support directory is under a path that is not valid UTF-8")
            raise ConfigDirError(f"{path}: config_files/{name} holds {{{key}}}, {values[key]!r}, which is not valid "
                                 f"UTF-8 text (a lone surrogate): {fix}") from exc
