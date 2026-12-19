# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read one graded repository arm and its normalized tool events."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from dokimi.files import InputError, refuse_device
from dokimi.repos import report

from .compare import checked


def text_input(path: Path) -> str:
    refuse_device(path)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise InputError(f"{path}: {exc}") from exc


def _events(path: Path) -> list[dict]:
    rows = []
    for i, line in enumerate(text_input(path).splitlines(), 1):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise InputError(f"{path}:{i}: invalid event JSON") from exc
        if not isinstance(event, dict) or not isinstance(event.get("kind"), str):
            raise InputError(f"{path}:{i}: expected an event object with kind")
        rows.append(event)
    if not rows:
        raise InputError(f"{path}: no events")
    return rows


def _kind(event: dict, operation: str) -> str | None:
    if operation.startswith("mcp__"):
        if event["kind"] != "tool" or not str(event.get("name")).startswith("mcp__"):
            return None
        return "target" if event["name"] == operation else "other"
    if event["kind"] != "command":
        return None
    try:
        argv = shlex.split(str(event.get("text", "")))
    except ValueError:
        return None
    route = operation.split()
    if not argv or Path(argv[0]).name != route[0]:
        return None
    if {"--help", "-h"}.intersection(argv):
        return "help"
    return "target" if argv[1:len(route)] == route[1:] else "other"


def _calls(events: list[dict], operation: str, codes: list[int]) -> list[dict]:
    calls = []
    for event in events:
        kind = _kind(event, operation)
        if not kind:
            continue
        rc = event.get("rc")
        output = event.get("output")
        call = {"kind": kind, "ok": rc in codes if type(rc) is int else None,
                "chars": len(output) if isinstance(output, str) else None}
        if event["kind"] == "command" and type(rc) is int and not event.get("rc_from"):
            call["exit_code"] = rc
        if kind == "help":
            argv = shlex.split(event["text"])
            call["scope"] = "root" if argv[1] in ("--help", "-h") else "operation"
        calls.append(call)
    return calls


def _row(cell: dict, path: Path, operation: str, codes: list[int]) -> dict:
    events = _events(path)
    grade, agent = cell["grade"], cell["agent"]
    if cell["score_task"]:
        raise InputError(f"{path}: expected a gate task")
    valid = grade["status"] == "graded" and not agent["is_error"] and not agent.get("trace_errors")
    prompts: list = [e.get("prompt_tokens") for e in events if e["kind"] == "turn" and not e.get("agent")]
    known = bool(prompts) and all(type(p) is int and p >= 0 for p in prompts)
    return {"task": cell["task"], "rep": cell.get("rep"), "model": cell["model"],
            "split": "train", "control": False, "passed": grade["success"] if valid else None,
            "turns": len(prompts) or None,
            **({} if valid else {"invalid_reason": "agent or trace error" if agent["is_error"] or agent.get("trace_errors")
                                 else "grade unavailable"}),
            "tokens": sum(prompts) if known else None, "peak": max(prompts) if known else None,
            "cost_usd": agent["cost_usd"], "seconds": agent.get("wall_s"),
            "calls": _calls(events, operation, codes)}


def collect(batch: Path, arm: str, operation: str, codes: list[int]) -> dict:
    if not operation.strip():
        raise InputError("empty operation")
    try:
        cells, missing = report.load_cells(batch)
        report.refuse_mixed_executions(cells, str(batch))
        if missing or report.load_probe_failed(batch) or report.load_unsupported(batch):
            raise InputError(f"{batch}: incomplete batch")
    except report.CellFileError as exc:
        raise InputError(str(exc)) from exc
    rows = [_row(c, batch / c["cell"] / "events.jsonl", operation, codes) for c in cells if c["arm"] == arm]
    if not rows:
        raise InputError(f"{batch}: no cells for {arm}")
    return checked({"schema_version": "tool_study.v1", "variant": arm,
                    "protocol": json.dumps([str(batch.resolve()), operation, sorted(codes)]),
                    "interface": "mcp" if operation.startswith("mcp__") else "cli", "rows": rows})
