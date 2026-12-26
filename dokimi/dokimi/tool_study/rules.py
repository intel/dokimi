# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Testable interventions. An observed symptom is evidence for a trial, not a cause."""

from __future__ import annotations

import re
from collections import Counter

from dokimi.files import InputError

from .compare import identity
from .contracts import first_choice, graded, route

_RULES = {
    "skipped_request": ("Required lookup skipped or another ID tried first", "Label common IDs as examples and require the requested ID first",
                        "Test an unlisted ID, an existing ID and a task allowing any method"),
    "early_fallback": ("Fallback issued before the missing result", "Wait for a confirmed missing result before substitution",
                       "Compare model turns and reject parallel lookups"),
    "unauthorized_fallback": ("Unapproved substitution", "Only substitute a user-approved ID after a confirmed absence",
                              "Test a timeout, a successful first lookup and a no-substitution request"),
    "missing_fallback": ("No fallback after confirmed absence", "Explain the missing result and the permitted next step",
                         "Test an allowed substitute and a case that forbids one"),
    "skill": ("Failed skill task without exposure to the change", "Test the instruction in the skill or an earlier server response",
              "Check delivery before the decision and retest the neighboring intent"),
    "unknown_command": ("Unknown command", "Include the verified invocation in the error",
                        "Keep exit codes and test an ambiguous command"),
    "discovery": ("No target call counted on a failed task", "Put a goal and the exact route first",
                  "Repeat with a competing operation and a no-tool control"),
    "selection": ("Another operation came first", "State which operation handles each intent",
                  "Swap listing order and test neighboring intents"),
    "arguments": ("Invalid invocation", "Show Call: with required arguments and the source of each ID",
                  "Vary input names and omit one required argument"),
    "semantics": ("Successful call, failed task", "Check the grader, then verify units, scope and missing values",
                  "Test zero, missing and partial results separately"),
    "efficiency": ("A result exceeded 4096 characters", "Offer a compact result and retain details on request",
                   "Measure input per success and test a task requiring details"),
    "recovery": ("Failed call with no subsequent successful target", "Return one valid next action with the error",
                 "Verify recovery and preserve the original error on invalid input"),
    "workflow": ("Three or more target calls", "Test a single operation for the repeated computation",
                 "Check intermediate results and final state on hidden inputs"),
    "control": ("Write without an earlier preview", "Document effects and a preview where available",
                "Verify the preview makes no changes and matches the actual effects"),
    "restraint": ("Tool use on a no-tool control", "State when the input already suffices",
                  "Retest a similar request that does require the tool"),
}


def inspect_help(text: str) -> dict:
    if not text.strip():
        raise InputError("empty CLI help")
    return {"interface": "cli", "chars": len(text), "lines": len(text.splitlines()),
            "first_lines": text.strip().splitlines()[:5],
            "signals": {"example": bool(re.search(r"(?im)^\s*(examples?\b|\$ )", text)),
                        "json": "json" in text.lower(), "preview": "--dry-run" in text,
                        "exit_codes": "exit code" in text.lower()}}


def _inspect_tool(tool: dict) -> dict:
    name = tool.get("name")
    schema = tool.get("inputSchema")
    if not isinstance(name, str) or not name.strip() or not isinstance(schema, dict):
        raise InputError("expected MCP tool name and inputSchema")
    props = schema.get("properties", {})
    if not isinstance(props, dict) or not all(isinstance(v, dict) for v in props.values()):
        raise InputError(f"{name}: invalid inputSchema properties")
    return {"name": name, "has_description": bool(str(tool.get("description") or "").strip()),
            "undocumented": [k for k, v in props.items() if not v.get("description")],
            "has_output_schema": isinstance(tool.get("outputSchema"), dict)}


def inspect_mcp(document: dict) -> dict:
    tools = document.get("tools") if isinstance(document, dict) else None
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise InputError("expected MCP tools/list result with a tools array")
    inventory = [_inspect_tool(t) for t in tools]
    names = [t["name"] for t in inventory]
    if len(set(names)) != len(names):
        raise InputError("duplicate MCP tool name")
    return {"interface": "mcp", "tools": inventory, "partial": bool(document.get("nextCursor"))}


def _earlier(first: dict, second: dict) -> bool:
    return "turn" not in first or "turn" not in second or first["turn"] < second["turn"]


def _preview_before_write(calls: list[dict]) -> bool:
    prior = []
    for call in calls:
        if call["kind"] == "preview":
            prior.append(call)
        if call["kind"] == "write":
            return any(_earlier(p, call) for p in prior)
    return True


def _sequence(calls: list[dict]) -> list[str]:
    kinds = [c["kind"] for c in calls]
    flags = []
    if "invalid" in kinds or any(c.get("error") == "parse" for c in calls):
        flags.append("arguments")
    if any((c.get("chars") or 0) > 4096 for c in calls):
        flags.append("efficiency")
    if kinds.count("target") >= 3:
        flags.append("workflow")
    if not _preview_before_write(calls):
        flags.append("control")
    return flags


def _unrecovered(calls: list[dict]) -> bool:
    last = max((i for i, c in enumerate(calls) if c["ok"] is False), default=-1)
    return last >= 0 and not any(c["kind"] == "target" and c["ok"] and _earlier(calls[last], c)
                                 for c in calls[last + 1:])


def _observations(row: dict) -> list[str]:
    calls = row["calls"]
    if row["control"]:
        return ["restraint"] if calls else []
    flags = _sequence(calls)
    if (choice := first_choice(row)) and choice["kind"] == "other":
        flags.insert(0, "selection")
    if any(c.get("error") == "unknown_command" for c in calls):
        flags.append("unknown_command")
    outcome = route(row)
    if outcome and outcome != "satisfied":
        return [*flags, outcome]
    if not row["passed"]:
        if row.get("cohort") == "skill" and row.get("exposed") is False:
            flags.append("skill")
        if any(c["kind"] == "target" and c["ok"] for c in calls):
            flags.append("semantics")
        elif not calls or all(c["kind"] in ("help", "other") for c in calls):
            flags.append("discovery")
    if outcome != "satisfied" and _unrecovered(calls):
        flags.append("recovery")
    return flags


def _drafts(surface: str, purpose: str | None, example: str | None) -> list[dict]:
    if purpose is None and example is None:
        return []
    if not purpose or not example or not purpose.strip() or not example.strip():
        raise InputError("provide both --purpose and --example")
    location = {"cli": "operation help", "mcp": "tool description", "library": "API reference",
                "skill": "skill description"}[surface]
    return [{"variant": "purpose", "location": location, "text": purpose},
            {"variant": "with-example", "location": location, "text": f"{purpose}\nExample: {example}"}]


def _competitors(rows: list[dict]) -> list[dict]:
    choices = [first_choice(r) for r in rows if not r["control"]]
    counts = Counter(c.get("name") for c in choices if c and c["kind"] == "other")
    return [{"name": name, "count": count} for name, count in counts.most_common()]


def failure_stage(row: dict) -> str:
    """Classify the last observable failure, preserving explicit harness evidence."""
    if row.get("invalid_reason"):
        return "harness"
    if row["passed"] is None:
        return "ungraded"
    if row["passed"]:
        return "passed"
    if route(row) not in (None, "satisfied"):
        return "protocol"
    if row["control"]:
        return "control"
    calls = [c for c in row["calls"] if c["kind"] in ("target", "other", "invalid")]
    if not calls:
        return "discovery"
    call = calls[-1]
    if call.get("error") == "protocol":
        return "protocol"
    if call.get("error") == "parse" or call["kind"] == "invalid":
        return "arguments"
    if call["kind"] == "other":
        return "selection"
    return {True: "verification", False: "execution", None: "unknown"}[call["ok"]]


def diagnose(study: dict, suggest: bool = False, purpose: str | None = None, example: str | None = None) -> dict:
    rows = [graded(r) for r in study["rows"] if not suggest or r["split"] == "train"]
    stages = Counter(failure_stage(r) for r in rows)
    rows = [r for r in rows if r["passed"] is not None]
    evidence = [(identity(row), code) for row in rows for code in _observations(row)]
    counts = Counter(code for _, code in evidence)
    findings = []
    for code, count in counts.most_common():
        observation, edit, control = _RULES[code]
        item = {"rule": code, "observation": observation, "count": count,
                "cases": [key for key, c in evidence if c == code]}
        if suggest:
            surface = "skill" if code == "skill" else study["interface"]
            item.update(change=edit, verify=control, surface=surface)
        findings.append(item)
    return {"variant": study["variant"], "scope": "train" if suggest else "all",
            "stages": dict(stages), "measured": len(rows), "skipped_shell_commands": sum(r.get("skipped_shell_commands", 0) for r in rows),
            "first_competitors": _competitors(rows), "findings": findings, "drafts": _drafts(study["interface"], purpose, example)}
