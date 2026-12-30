# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Describe public entry points and draft measurable changes to their discovery graph."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.files import InputError, read_json_input

from .rules import diagnose

_NAMES = {
    "cli": re.compile(r"[\w./-]+(?: [\w-]+)*", re.ASCII),
    "mcp": re.compile(r"mcp__[\w-]+__[\w.-]+", re.ASCII),
    "skill": re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"),
    "library": re.compile(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", re.ASCII),
}


def public_names(operation: dict) -> tuple[str, ...]:
    return (operation["name"], *operation.get("aliases", ()))


def _unique_operations(graph: dict) -> dict[str, dict]:
    operations = {op["id"]: op for op in graph["operations"]}
    if len(operations) != len(graph["operations"]):
        raise InputError("interface graph has duplicate operation IDs")
    names = [name for op in graph["operations"] for name in public_names(op)]
    if len(set(names)) != len(names):
        raise InputError("interface graph has duplicate public names")
    if any(not _NAMES[graph["interface"]].fullmatch(name) for name in names):
        raise InputError(f"interface graph has an invalid {graph['interface']} name")
    return operations


def _ancestors(operations: dict[str, dict], key: str) -> Iterable[str]:
    seen = {key}
    while parent := operations[key].get("parent"):
        if parent in seen:
            raise InputError(f"interface graph has a parent cycle at {parent}")
        seen.add(parent)
        yield parent
        key = parent


def check_graph(graph: dict) -> dict[str, dict]:
    if not isinstance(graph, dict):
        raise InputError("interface graph must be a JSON object")
    try:
        validate_artifact("tool_interface", graph)
    except ArtifactValidationError as exc:
        raise InputError(f"interface graph: {exc}") from exc
    operations = _unique_operations(graph)
    for key, op in operations.items():
        references = {*op.get("alternatives", ())}
        if "parent" in op:
            references.add(op["parent"])
        if key in references or references - operations.keys():
            raise InputError(f"interface graph has an invalid link from {key}")
    for key in operations:
        for _ in _ancestors(operations, key):
            pass
    return operations


def read_graph(path: Path) -> dict:
    graph = read_json_input(path)
    check_graph(graph)
    return graph


def _name_prefix(interface: str, name: str) -> tuple[str, str]:
    if interface == "mcp":
        server, _ = name[5:].split("__", 1)
        return f"mcp__{server}__", "_"
    if interface == "cli":
        return name.split()[0] + " ", "-"
    if interface == "library":
        parent, separator, _ = name.rpartition(".")
        return parent + separator, "_"
    return "", "-"


def _rename(interface: str, target: dict, existing: set[str]) -> dict:
    prefix, separator = _name_prefix(interface, target["name"])
    words = re.findall(r"[a-z][a-z0-9]*", target["purpose"].lower(), re.ASCII)
    for size in range(min(len(words), 4), 1, -1):
        name = prefix + separator.join(words[:size])
        if name not in existing and _NAMES[interface].fullmatch(name):
            return {**target, "name": name, "aliases": list(public_names(target))}
    return target


def _clarify(target: dict, competitors: list[dict]) -> dict:
    info = target.get("description", "").strip()
    parts = [info, target["purpose"]]
    if competitors:
        alternatives = ", ".join(f"{op['name']} ({op['purpose']})" for op in competitors)
        parts.append(f"Related operations: {alternatives}.")
    description = "\n".join(dict.fromkeys(part for part in parts if part))
    return {**target, "description": description}


def _restructure(target: dict, competitors: list[dict]) -> dict[str, dict]:
    changed = {}
    for competitor in competitors:
        links = competitor.get("alternatives", [])
        if target["id"] not in links:
            changed[competitor["id"]] = {**competitor, "alternatives": [*links, target["id"]]}
    if "parent" in target:
        changed[target["id"]] = {key: value for key, value in target.items() if key != "parent"}
    return changed


def _changed_graph(graph: dict, edits: dict[str, dict]) -> dict:
    candidate = {**graph, "operations": [edits.get(op["id"], op) for op in graph["operations"]]}
    check_graph(candidate)
    return candidate


def variants(graph: dict, target_id: str, study: dict) -> dict[str, dict]:
    operations = check_graph(graph)
    if target_id not in operations or study["interface"] != graph["interface"]:
        raise InputError("study must match the graph interface and target operation ID")
    if study.get("operation", target_id) != target_id:
        raise InputError("study records a different target operation ID")
    if not any(row["split"] == "train" for row in study["rows"]):
        raise InputError("interface variants require training tasks")
    target = operations[target_id]
    names = {name: op for op in operations.values() for name in public_names(op)}
    rivals = diagnose(study, suggest=True)["first_competitors"]
    ids = dict.fromkeys(names[r["name"]]["id"] for r in rivals if r["name"] in names)
    competitors = [operations[key] for key in ids if key != target_id]
    renamed = _rename(graph["interface"], target, set(names))
    clarified = _clarify(target, competitors)
    regrouped = _restructure(target, competitors)
    candidates = {
        "rename": _changed_graph(graph, {target_id: renamed}),
        "describe": _changed_graph(graph, {target_id: clarified}),
        "graph": _changed_graph(graph, regrouped),
    }
    combined = {**renamed, "description": clarified["description"]}
    if target_id in regrouped:
        combined.pop("parent")
    candidates["combined"] = _changed_graph(graph, {**regrouped, target_id: combined})
    unique: dict[str, dict] = {}
    for label, candidate in candidates.items():
        if candidate != graph and candidate not in unique.values():
            unique[label] = candidate
    return unique
