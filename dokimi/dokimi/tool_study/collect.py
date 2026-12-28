# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read one graded repository arm and its normalized tool events."""

from __future__ import annotations

import json
import shlex
from io import StringIO
from itertools import takewhile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import cast

from dokimi.files import InputError, refuse_device
from dokimi.repos import report
from dokimi.repos.compare_values import agent_outage
from dokimi.repos.shell_redirects import masked
from dokimi.repos.transcript import TRACE_NOTICES

from .compare import checked
from .study_spec import CollectionSpec, library_event, library_first_choice_ambiguous, skill_event, skill_globs


_FORMATS = {"claude-code": "claude-stream-json", "codex": "codex-json", "codex-review": "codex-json",
            "copilot": "copilot-json", "copilot-review": "copilot-json"}
_EVENT_IDENTIFIERS = {"command": "text", "tool": "name"}


def text_input(path: Path) -> str:
    refuse_device(path)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise InputError(f"{path}: {exc}") from exc


def _events(path: Path) -> tuple[list[dict], bool]:
    rows = []
    invalid_identifiers = False
    for i, line in enumerate(StringIO(text_input(path)), 1):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise InputError(f"{path}:{i}: invalid event JSON") from exc
        if not isinstance(event, dict) or not isinstance(event.get("kind"), str):
            raise InputError(f"{path}:{i}: expected an event object with kind")
        if field := _EVENT_IDENTIFIERS.get(event["kind"]):
            value = event.get(field)
            if not isinstance(value, str):
                raise InputError(f"{path}:{i}: {event['kind']} event requires string {field}")
            if not value.strip():
                # Existing converters can write an empty identifier for an unreadable call.
                invalid_identifiers = True
                continue
        rows.append(event)
    return rows, invalid_identifiers


def _mcp_name(event: dict, harness: str) -> str | None:
    if event["kind"] != "tool":
        return None
    name = event["name"]
    if name.startswith("mcp__"):
        return name
    if harness == "codex-json" and "." in name:
        server, tool = name.split(".", 1)
        return f"mcp__{server}__{tool}"
    return None


def _executable_name(arg: str) -> str:
    path = PurePosixPath(arg)
    return path.stem if path.suffix.lower() in (".exe", ".cmd", ".bat") else path.name


def _command_body(text: str) -> tuple[str, bool]:
    text = text.strip()
    # PowerShell uses a leading call operator to invoke a quoted executable path.
    if text.startswith(("& ", "&\t")):
        return text[1:].lstrip(" \t"), True
    return text, False


def _shell_command(text: str) -> bool:
    body, _ = _command_body(text)
    shell_text = masked(body)
    return any(operator in shell_text for operator in "|&;()<>\r\n")


def _direct_events(events: list[dict], interface: str) -> tuple[list[dict], int]:
    if interface != "cli":
        return events, 0
    direct = [event for event in events if event["kind"] != "command" or not _shell_command(event["text"])]
    return direct, len(events) - len(direct)


def _command_args(text: str, executables: set[str]) -> list[str]:
    text, powershell = _command_body(text)
    executable = text.lstrip("\"'")
    windows_path = powershell or PureWindowsPath(executable).drive or executable.startswith((".\\", "..\\"))
    if not windows_path:
        argv = shlex.split(text)
        if not argv or _executable_name(argv[0]) in executables or "\\" not in text:
            return argv
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    argv = list(lexer)
    if argv and (windows_path or ("/" not in argv[0] and "\\" in argv[0])):
        argv[0] = PureWindowsPath(argv[0]).name
    return argv


def _cli_route(argv: list[str], operation: str) -> bool:
    route = operation.split()
    return (_executable_name(argv[0]) == _executable_name(route[0])
            and argv[1:len(route)] == route[1:])


def _cli_call(event: dict, spec: CollectionSpec) -> dict | None:
    if event["kind"] != "command":
        return None
    routes = (*spec.targets, *spec.competitors)
    executables = {_executable_name(route.split()[0]) for route in routes}
    try:
        argv = _command_args(event["text"], executables)
    except ValueError:
        return None
    if not argv or _executable_name(argv[0]) not in executables:
        return None
    options = tuple(takewhile(lambda arg: arg != "--", argv[1:]))
    if "--help" in options or options[:1] == ("-h",) or options[-1:] == ("-h",):
        return {"kind": "help", "scope": "root" if argv[1] in ("--help", "-h") else "operation"}
    name = max((route for route in routes if _cli_route(argv, route)), key=lambda route: len(route.split()), default=None)
    return _named_call("target" if name in spec.targets else "other", name)


def _named_call(kind: str, name: str | None) -> dict:
    return {"kind": kind, **({"name": name} if name is not None else {})}


def _operation_call(name: str, spec: CollectionSpec) -> dict:
    return _named_call("target" if name in spec.targets else "other", name)


def _identify(event: dict, spec: CollectionSpec, harness: str) -> dict | None:
    if spec.interface == "cli":
        return _cli_call(event, spec)
    if spec.interface == "mcp":
        name = _mcp_name(event, harness)
    else:
        name = skill_event(event) if spec.interface == "skill" else library_event(event)
    return _operation_call(name, spec) if name is not None else None


def _calls(events: list[dict], spec: CollectionSpec, codes: list[int], harness: str) -> list[dict]:
    calls: list[dict] = []
    for event in events:
        if spec.interface == "skill" and event["kind"] == "command":
            calls.extend(dict(_operation_call(name, spec), ok=None, chars=None) for name in skill_globs(event, spec))
            continue
        call = _identify(event, spec, harness)
        if call is None:
            continue
        rc = event.get("rc")
        output = event.get("output")
        exact = event["kind"] == "command" and not event.get("rc_from") and harness != "claude-stream-json"
        success = codes if exact and call["kind"] == "target" else [0]
        ok = False if event.get("denied") else rc in success if type(rc) is int else None
        call.update(ok=ok, chars=len(output) if isinstance(output, str) else None)
        if exact and type(rc) is int:
            call["exit_code"] = rc
        calls.append(call)
    return calls


def _invalid_reason(cell: dict, path: Path) -> str | None:
    trace_errors = cell["agent"].get("trace_errors", [])
    if not isinstance(trace_errors, list) or any(not isinstance(msg, str) for msg in trace_errors):
        raise InputError(f"{path.with_name('result.json')}: agent.trace_errors must be an array of strings")
    if cell["agent"].get("result_subtype") != "error_max_turns" and agent_outage(cell):
        return "agent outage"
    notes = (*TRACE_NOTICES, "run_context.json not written")
    if any(not msg.startswith(notes) for msg in trace_errors):
        return "trace error"
    if cell["grade"]["status"] not in ("graded", "grader_failure"):
        return "grade unavailable"
    return None


def _empty_completion(harness: str, cell: dict) -> bool:
    if harness != "copilot-json":
        return False
    process = cell.get("process")
    calls = process.get("tool_calls") if isinstance(process, dict) else None
    if calls is not None:
        return type(calls) is int and calls == 0
    return (cell["agent"]["num_turns"] or 0) > 0


def _turn_counts(events: list[dict], field: str) -> list[int]:
    counts = [e.get(field) for e in events]
    return cast(list[int], counts) if all(type(count) is int and count >= 0 for count in counts) else []


def _measure_usage(events: list[dict], agent: dict, harness: str) -> dict:
    main_turns = [e for e in events if e["kind"] == "turn" and not e.get("agent")]
    prompts = _turn_counts(main_turns, "prompt_tokens")
    outputs = _turn_counts(main_turns, "output") if harness != "claude-stream-json" else []
    recorded_turns = agent.get("num_turns")
    turns = len(main_turns) or (recorded_turns if type(recorded_turns) is int else None)
    return {"tokens": sum(prompts) if prompts else None, "peak": max(prompts) if prompts else None,
            "output": sum(outputs) if outputs else None,
            "turns": turns if harness != "codex-json" else None}


def _row(cell: dict, path: Path, spec: CollectionSpec, codes: list[int], trace_format: str | None) -> dict:
    events, invalid_identifiers = _events(path)
    grade, agent = cell["grade"], cell["agent"]
    name = cell.get("harness")
    harness = trace_format or _FORMATS.get(str(name), "")
    if name and not harness:
        raise InputError(f"{path}: specify --trace-converter for custom harness {name}")
    if cell["score_task"]:
        raise InputError(f"{path}: expected a gate task")
    reason = _invalid_reason(cell, path) or ("trace error" if invalid_identifiers else None)
    if not events and reason is None and not _empty_completion(harness, cell):
        raise InputError(f"{path}: no events")
    passed = False if grade["status"] == "grader_failure" else grade["success"]
    direct, skipped = _direct_events(events, spec.interface)
    family = cell.get("family", cell["task"])
    ambiguous = spec.interface == "library" and library_first_choice_ambiguous(direct, spec)
    return {"task": cell["task"], "rep": cell.get("rep"), "model": cell["model"],
            "family": family, "split": "holdout" if family in spec.holdout else "train",
            "control": cell["task"] in spec.controls, "passed": None if reason else passed,
            **_measure_usage(events, agent, harness), **({"invalid_reason": reason} if reason else {}),
            "cost_usd": agent["cost_usd"], "seconds": agent.get("wall_s"),
            **({"skipped_shell_commands": skipped} if skipped else {}),
            **({"first_choice_ambiguous": True} if ambiguous else {}),
            "calls": _calls(direct, spec, codes, harness)}


def read_batch(batch: Path) -> list[dict]:
    try:
        cells, missing = report.load_cells(batch)
        report.refuse_mixed_executions(cells, str(batch))
        if missing or report.load_probe_failed(batch) or report.load_unsupported(batch):
            raise InputError(f"{batch}: incomplete batch")
    except report.CellFileError as exc:
        raise InputError(str(exc)) from exc
    return cells


def collect_arm(batch: Path, cells: list[dict], arm: str, spec: CollectionSpec, codes: list[int],
                trace_format: str | None = None, *, check_tasks: bool = True) -> dict:
    spec.validate()
    selected = [c for c in cells if c["arm"] == arm]
    rows = [_row(c, batch / c["cell"] / "events.jsonl", spec, codes, trace_format) for c in selected]
    if not rows:
        raise InputError(f"{batch}: no cells for {arm}")
    if check_tasks:
        spec.validate_tasks(rows)
    executions = sorted({json.dumps([c.get(k) for k in ("model", "model_resolved", "harness", "harness_version")])
                         for c, row in zip(selected, rows, strict=True)
                         if row.get("invalid_reason") != "agent outage" or c.get("model_resolved") is not None})
    return checked({"schema_version": "tool_study.v1", "variant": arm,
                    "protocol": json.dumps([spec.operation_id or spec.operation, sorted(codes), executions, trace_format]),
                    "interface": spec.interface, "rows": rows,
                    **({"operation": spec.operation_id} if spec.operation_id is not None else {})})


def collect(batch: Path, arm: str, operation: str, codes: list[int], trace_format: str | None = None,
            *, spec: CollectionSpec | None = None) -> dict:
    spec = spec or CollectionSpec("mcp" if operation.startswith("mcp__") else "cli", operation)
    return collect_arm(batch, read_batch(batch), arm, spec, codes, trace_format)
