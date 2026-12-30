# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Install matched helper treatments and calculate their paired Usage effect."""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

from dokimi.files import InputError

from .adapters import Unavailable
from .scoring import usage_summary

_ENV_NAME = r"[a-zA-Z_][a-zA-Z0-9_]*"
_CLAUDE_ENV = re.compile(r"\$\{(" + _ENV_NAME + r")(?:(:-)[^}]*)?\}")
_MCP_FILES = {"claude-code": ("claude-mcp.json", "mcpServers"), "codex": ("codex-mcp.toml", "mcp_servers")}


@dataclass(frozen=True)
class McpConfig:
    name: str
    text: str
    data: dict[str, Any]
    env_names: set[str]
    required_env: set[str]

    def missing(self) -> list[str]:
        return sorted(name for name in self.required_env if not os.environ.get(name))


@dataclass(frozen=True)
class Helper:
    name: str
    root: Path
    overlay: Path | None = field(default=None, repr=False, compare=False)
    configs: dict[str, McpConfig] = field(default_factory=dict, repr=False, compare=False)

    def validate(self, snapshot: Path | None = None) -> Helper:
        overlay = self.root / "workspace"
        configs = {agent: self._load_mcp(filename, key) for agent, (filename, key) in _MCP_FILES.items()
                   if (self.root / filename).is_file()}
        if not (overlay.is_dir() or configs):
            raise InputError(f"{self.name}: expected workspace/, claude-mcp.json or codex-mcp.toml")
        if not overlay.is_dir():
            return Helper(self.name, self.root, configs=configs)
        try:
            if not any(overlay.iterdir()):
                raise InputError(f"{self.name}: workspace/ is empty")
            if snapshot is not None:
                overlay = shutil.copytree(overlay, snapshot)
        except OSError as exc:
            raise InputError(f"{self.name}: cannot copy workspace/ overlay: {exc}") from exc
        return Helper(self.name, self.root, overlay, configs)

    def _load_mcp(self, filename: str, key: str) -> McpConfig:
        path = self.root / filename
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text) if key == "mcpServers" else tomllib.loads(text)
        except (ValueError, OSError) as exc:
            raise InputError(f"{self.name}: invalid MCP configuration in {filename}: {exc}") from None
        if not _servers(data, key):
            raise InputError(f"{self.name}: invalid MCP configuration: {filename} needs exactly the {key} table")
        if key == "mcpServers":
            names, required = _claude_env_names(data[key])
        else:
            names = required = _codex_env_names(data[key])
        config = McpConfig(filename, text, data, names, required)
        if missing := config.missing():
            raise InputError(f"{self.name}: {filename} references unset or empty variables: {', '.join(missing)}")
        return config

    def applies_to(self, agent: str) -> bool:
        return agent in self.configs if self.configs else self.overlay is not None

    def check_env_overrides(self, agent: str, overrides: dict[str, str], source: Mapping[str, str], label: str) -> None:
        server = self.configs.get(agent)
        if server is None:
            return
        assigned = {os.path.normcase(name): value for name, value in overrides.items()}
        conflicts = sorted(name for name in server.env_names
                           if (key := os.path.normcase(name)) in assigned and source.get(name) != assigned[key])
        if conflicts:
            raise InputError(f"{self.name}: {server.name} references variables that conflict with {label}: "
                             f"{', '.join(conflicts)}. Use a different variable name for the helper.")

    def install(self, workspace: Path, config: Path, agent: str, argv: list[str]) -> dict[str, str]:
        """Install this treatment and return its explicitly requested process environment."""
        if self.overlay is not None:
            shutil.copytree(self.overlay, workspace, dirs_exist_ok=True)
        server = self.configs.get(agent)
        if server is None:
            return {}
        if missing := server.missing():
            raise Unavailable(f"{self.name}: {server.name} references unset or empty variables: {', '.join(missing)}")
        if agent == "claude-code":
            local = config / server.name
            local.write_text(server.text, encoding="utf-8", errors="replace")
            # The launcher may be node.exe plus a script. Add flags before `-- PROMPT`.
            argv[-2:-2] = ["--strict-mcp-config", "--mcp-config", str(local)]
        else:
            settings_file = config / "config.toml"
            settings = tomllib.loads(settings_file.read_text(encoding="utf-8"))
            settings_file.write_text(tomli_w.dumps(settings | server.data), encoding="utf-8", errors="replace")
        return {name: os.environ[name] for name in server.env_names if name in os.environ}


def _claude_env_names(servers: dict[str, Any]) -> tuple[set[str], set[str]]:
    # Claude expands references in command, args, env values, url and header values.
    def refs(value: Any) -> set[tuple[str, str]]:
        if isinstance(value, str):
            return set(_CLAUDE_ENV.findall(value))
        if isinstance(value, list):
            return {ref for item in value for ref in refs(item)}
        if isinstance(value, dict):
            return {ref for item in value.values() for ref in refs(item)}
        return set()

    references = {ref for server in servers.values() if isinstance(server, dict)
                  for key in ("command", "args", "env", "url", "headers") for ref in refs(server.get(key))}
    return {name for name, _ in references}, {name for name, default in references if not default}


def _codex_env_names(servers: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for server in servers.values():
        if not isinstance(server, dict):
            continue
        candidates = [server.get("bearer_token_env_var")]
        if isinstance(env_vars := server.get("env_vars"), list):
            candidates.extend(env_vars)
        if isinstance(headers := server.get("env_http_headers"), dict):
            candidates.extend(headers.values())
        names.update(name for name in candidates if isinstance(name, str) and re.fullmatch(_ENV_NAME, name))
    return names


def _servers(config: Any, key: str) -> bool:
    return isinstance(config, dict) and set(config) == {key} and isinstance(config[key], dict) and bool(config[key])


def helper_effects(rows: list[dict[str, Any]], helpers: tuple[Helper, ...], repeats: int) -> dict[str, Any]:
    if not helpers:
        return {"status": "FAIL", "reason": "no shipping helper declared", "comparisons": [], "qualifying_helpers": []}
    per_helper = {helper.name: _paired(rows, helper.name, repeats) for helper in helpers}
    qualifying = [name for name, results in per_helper.items()
                  if results and all(row["effect"] is not None and row["effect"] >= 0 for row in results)]
    comparisons = [row for results in per_helper.values() for row in results]
    if any(row["effect"] is not None and row["effect"] < 0 for row in comparisons):
        status = "FAIL"
    else:
        status = "PASS" if len(qualifying) == len(helpers) else "INCONCLUSIVE"
    return {"status": status, "comparisons": comparisons, "qualifying_helpers": qualifying}


def _paired(rows: list[dict[str, Any]], helper: str, repeats: int) -> list[dict[str, Any]]:
    before, after = paired_usage(rows, helper, repeats)
    # mutation-ok[flip-bool]: paired_usage gives one row per agent and model on each side, so the lengths match
    return [_delta(a, b, helper) for a, b in zip(before, after, strict=True)]


def paired_usage(rows: list[dict[str, Any]], helper: str, repeats: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Usage rows of the base arm and of ``helper``, in the same agent and model order, over the pairs scored in both."""
    base = {_cell(r): r for r in rows if r["arm"] == "base"}
    treated = {_cell(r): r for r in rows if r["arm"] == helper}
    left, right = [], []
    for key, row in base.items():
        with_helper = treated.get(key, {**row, "arm": helper, "points": None})
        if not _scored(row) or not _scored(with_helper):
            row = {**row, "verdict": "INCONCLUSIVE", "points": None}
            with_helper = {**with_helper, "verdict": "INCONCLUSIVE", "points": None}
        left.append(row)
        right.append(with_helper)
    return usage_summary(left, repeats), usage_summary(right, repeats)


def _scored(row: dict[str, Any]) -> bool:
    return row["verdict"] in ("PASS", "FAIL") and row["points"] is not None


def _cell(row: dict[str, Any]) -> tuple[str, str, str, int]:
    return row["agent"], row["model"], row["task"], row["repeat"]


def _delta(left: dict[str, Any], right: dict[str, Any], helper: str) -> dict[str, Any]:
    baseline, treated = left["usage"], right["usage"]
    effect = treated - baseline if treated is not None and baseline is not None else None
    return {"helper": helper, "agent": left["agent"], "model": left["model"], "base_usage": baseline,
            "helper_usage": treated, "effect": effect, "coverage": left["rubric_coverage"]}
