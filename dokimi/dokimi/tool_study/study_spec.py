# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The public operation names and frozen task assignment of a study."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from dokimi.files import InputError
from dokimi.repos.shell_glob import shell_glob_listed

INTERFACES = ("cli", "mcp", "skill", "library")
_SKILL_DIRS = {(".claude", "skills"), (".agents", "skills"), (".codex", "skills"), (".github", "skills")}


@dataclass(frozen=True)
class CollectionSpec:
    interface: str
    operation: str
    aliases: tuple[str, ...] = ()
    competitors: tuple[str, ...] = ()
    holdout: tuple[str, ...] = ()
    controls: tuple[str, ...] = ()
    operation_id: str | None = None

    @property
    def targets(self) -> tuple[str, ...]:
        return (self.operation, *self.aliases)

    def validate(self) -> None:
        if self.interface not in INTERFACES:
            raise InputError(f"unknown study interface: {self.interface}")
        names = (*self.targets, *self.competitors)
        if any(not name.strip() for name in names):
            raise InputError("empty operation")
        if len(set(names)) != len(names):
            raise InputError("study operation names and aliases must be distinct")
        if self.interface == "mcp" and any(not name.startswith("mcp__") for name in names):
            raise InputError("MCP operations require full mcp__server__tool names")

    def validate_tasks(self, rows: list[dict]) -> None:
        unknown_families = set(self.holdout) - {row["family"] for row in rows}
        unknown_controls = set(self.controls) - {row["task"] for row in rows}
        if unknown_families or unknown_controls:
            raise InputError(f"unknown study families {sorted(unknown_families)} or control tasks {sorted(unknown_controls)}")


def skill_event(event: dict) -> str | None:
    if event["kind"] == "tool" and event["name"] == "Skill":
        name = event.get("skill")
        if isinstance(name, str) and (leaf := name.rsplit(":", 1)[-1].strip()):
            return leaf
    if event["kind"] == "read" and isinstance(path := event.get("path"), str):
        parts = PurePosixPath(path.replace("\\", "/")).parts
        if len(parts) >= 4 and parts[-4:-2] in _SKILL_DIRS and parts[-1] == "SKILL.md":
            return parts[-2]
    return None


def skill_globs(event: dict, spec: CollectionSpec) -> list[str]:
    patterns = event.get("globbed")
    if event["kind"] != "command" or event.get("denied") or not isinstance(patterns, list):
        return []
    files = {f"{root}/{directory}/{name}/SKILL.md": name for root, directory in sorted(_SKILL_DIRS)
             for name in sorted((*spec.targets, *spec.competitors))}
    return [files[path] for pattern in patterns if isinstance(pattern, str)
            for path in shell_glob_listed(pattern, files)]


def library_event(event: dict) -> str | None:
    if event["kind"] == "probe" and isinstance(pattern := event.get("pattern"), str) and pattern.startswith("py:"):
        return pattern[3:] or None
    if event["kind"] != "choice" or event.get("act") not in ("import", "use"):
        return None
    name = event.get("candidate")
    return name if isinstance(name, str) and name.strip() else None


def library_first_choice_ambiguous(events: list[dict], spec: CollectionSpec) -> bool:
    """Derived events after one command or edit give evidence without source order."""
    names: set[str] = set()
    grouped = False
    for event in events:
        kind = event["kind"]
        if kind not in ("choice", "probe"):
            if names:
                break
            grouped = kind in ("command", "edit")
        elif name := library_event(event):
            if not grouped:
                return False
            names.add(spec.operation if name in spec.targets else name)
    return len(names) > 1
