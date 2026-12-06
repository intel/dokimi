# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Install matched helper treatments and calculate their paired Usage effect."""

from __future__ import annotations

import json
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.files import InputError

from .scoring import usage_summary


@dataclass(frozen=True)
class Helper:
    name: str
    root: Path

    def validate(self) -> None:
        workspace = self.root / "workspace"
        codex = self.root / "codex-mcp.toml"
        claude = self.root / "claude-mcp.json"
        if not (workspace.is_dir() or claude.is_file() or codex.is_file()):
            raise InputError(f"{self.name}: expected workspace/, claude-mcp.json or codex-mcp.toml")
        if workspace.is_dir() and not any(workspace.iterdir()):
            raise InputError(f"{self.name}: workspace/ is empty")
        try:
            if claude.is_file() and not _servers(json.loads(claude.read_text(encoding="utf-8")), "mcpServers"):
                raise ValueError("claude-mcp.json needs mcpServers")
            if codex.is_file() and not _servers(tomllib.loads(codex.read_text(encoding="utf-8")), "mcp_servers"):
                raise ValueError("codex-mcp.toml needs exactly the mcp_servers table")
        except (ValueError, OSError):
            raise InputError(f"{self.name}: invalid MCP configuration") from None

    def applies_to(self, agent: str) -> bool:
        config = {"claude-code": "claude-mcp.json", "codex": "codex-mcp.toml"}.get(agent)
        return (self.root / "workspace").is_dir() or (config is not None and (self.root / config).is_file())

    def install(self, workspace: Path, config: Path, agent: str, argv: list[str]) -> None:
        overlay = self.root / "workspace"
        if overlay.is_dir():
            shutil.copytree(overlay, workspace, dirs_exist_ok=True)
        if agent == "claude-code" and (server := self.root / "claude-mcp.json").is_file():
            local = config / server.name
            shutil.copyfile(server, local)
            # The launcher may be node.exe plus a script. Add flags before `-- PROMPT`.
            argv[-2:-2] = ["--strict-mcp-config", "--mcp-config", str(local)]
        if agent == "codex" and (server := self.root / "codex-mcp.toml").is_file():
            with (config / "config.toml").open("a", encoding="utf-8") as file:
                file.write("\n" + server.read_text(encoding="utf-8"))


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
    before = usage_summary(left, repeats)
    after = usage_summary(right, repeats)
    return [_delta(a, b, helper) for a, b in zip(before, after, strict=True)]


def _scored(row: dict[str, Any]) -> bool:
    return row["verdict"] in ("PASS", "FAIL") and row["points"] is not None


def _cell(row: dict[str, Any]) -> tuple[str, str, str, int]:
    return row["agent"], row["model"], row["task"], row["repeat"]


def _delta(left: dict[str, Any], right: dict[str, Any], helper: str) -> dict[str, Any]:
    baseline, treated = left["usage"], right["usage"]
    effect = treated - baseline if treated is not None and baseline is not None else None
    return {"helper": helper, "agent": left["agent"], "model": left["model"], "base_usage": baseline,
            "helper_usage": treated, "effect": effect, "coverage": left["rubric_coverage"]}
