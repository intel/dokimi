# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Memory usage, grounding and recall probe CLI leaves (#728)."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace, _SubParsersAction
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.memory.store import MemoryStore


def _snapshot(path: str) -> MemoryStore:
    from dokimi.memory.store import MemoryStoreError, read_claude_memory

    if not path:
        raise InputError("snapshot directory is empty")
    try:
        return read_claude_memory(path, strict=True)
    except (MemoryStoreError, OSError) as exc:
        raise InputError(str(exc)) from None


def cmd_usage(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.context.session_log import SessionError
    from dokimi.memory.usage import report

    try:
        data = report(_snapshot(args.snapshot), args.logs, args.memory_root)
    except SessionError as exc:
        raise InputError(str(exc)) from None
    if args.json:
        cli_output.emit_leaf("memory usage", data)
        return
    print(f"Sessions: {data['sessions']}  Logs: {data['logs']}  Read errors: {data['read_errors']}")
    for path, note in data["notes"].items():
        print(f"{path!r}  reads={note['reads']}/{note['read_requests']}  "
              f"injections={note['injections']}  sessions={note['sessions']}")


def cmd_event(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.artifacts import stamp, validate_artifact
    from dokimi.context.session_log import SessionError
    from dokimi.memory.event import report

    try:
        data = stamp("memory_event", dict(report(args.before, args.after, args.logs, args.memory_root)))
    except SessionError as exc:
        raise InputError(str(exc)) from None
    validate_artifact("memory_event", data)
    if args.json:
        cli_output.emit_leaf("memory event", data)
        return
    if data["scope"] is None:
        print(f"Full context ({', '.join(data['fallback_reasons'])})")
    else:
        print(f"Scoped context ({len(data['scope'])} paths)")
    print(data["note"])


def cmd_budget(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.context.session_log import SessionError
    from dokimi.memory.budget import report

    if args.memory_root is not None and not args.logs:
        raise InputError("--memory-root requires session logs")
    try:
        data = report(args.snapshot, args.logs, args.memory_root)
    except SessionError as exc:
        raise InputError(str(exc)) from None
    if args.json:
        cli_output.emit_leaf("memory budget", data)
        return
    index = f"{data['index_bytes']} bytes" if data["index_present"] else "missing"
    print(f"MEMORY.md: {index}  Startup: {data['startup_bytes_per_session']} bytes per session  "
          f"Beyond limit: {data['index_bytes_beyond_limit']} bytes")
    if (observed := data["observed"]) is not None:
        print(f"Sessions: {observed['sessions']}  Startup: {observed['startup_bytes']} bytes  "
              f"On demand: {observed['on_demand_full_file_bytes']} bytes using full file sizes  "
              f"Read errors: {observed['read_errors']}  "
              f"Accesses without snapshot size: {observed['accesses_without_snapshot_size']}")
    for path, size in data["files"].items():
        line = f"{path!r}  {size} bytes"
        if observed is not None:
            line += f"  On demand: {observed['on_demand_by_path'].get(path, 0)} bytes"
        print(line)


def cmd_ground(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.memory.ground import report

    data = report(_snapshot(args.snapshot), args.repo, online=args.gh)
    if args.json:
        cli_output.emit_leaf("memory ground", data)
        return
    for path, note in data["notes"].items():
        print(f"{path!r}  {note['verdict']}")
        for check in note["references"]:
            print(f"  line {check['line']}  {check['target']!r}  {check['verdict']}  {check['observed']}")


def cmd_probe(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.memory.probe import report

    data = report(args.recording)
    if args.json:
        cli_output.emit_leaf("memory probe", data)
        return
    print(f"Model: {data['model']!r}  Cases: {data['case_count']}  Trials: {data['trial_count']}")
    for arm, totals in data["arms"].items():
        print(f"{arm}  recall={totals['recalled']}/{totals['trials']}  "
              f"tasks={totals['task_passed']}/{totals['trials']}  "
              f"tokens={totals['input_tokens']} input, {totals['output_tokens']} output")
    for trial in data["trials"]:
        for measure, arms in (("recall_lost", trial["recall_lost"]), ("task_regressions", trial["task_regressions"])):
            if arms:
                print(f"{trial['case']} repeat {trial['repeat']}  {measure}: {', '.join(arms)}")


def register(sub: _SubParsersAction[ArgumentParser]) -> None:
    event = sub.add_parser("event", help="Build a Dream event from observed Claude Code memory paths.")
    event.add_argument("before", metavar="BEFORE", help="Baseline memory snapshot directory")
    event.add_argument("after", metavar="AFTER", help="Target memory snapshot directory")
    event.add_argument("logs", nargs="+", help="Claude Code JSONL session log paths")
    event.add_argument("--memory-root", help="Original absolute memory directory when the snapshots were copied")
    event.add_argument("--json", action="store_true", help="Print cli_output.v1 with the event artifact under data")
    event.set_defaults(func=cmd_event, cli_kind="memory event", emits_cli_output=True)

    usage = sub.add_parser("usage", help="Count observed reads and injections from Claude Code session logs.")
    usage.add_argument("snapshot", help="Claude Code memory snapshot directory")
    usage.add_argument("logs", nargs="+", help="Claude Code JSONL session log paths")
    usage.add_argument("--memory-root", help="Original absolute memory directory when the snapshot was copied")
    usage.add_argument("--json", action="store_true", help="Print cli_output.v1 with the report under data")
    usage.set_defaults(func=cmd_usage, cli_kind="memory usage", emits_cli_output=True)

    budget = sub.add_parser("budget", help="Measure startup index bytes and size observed reads and injections.")
    budget.add_argument("snapshot", help="Claude Code memory snapshot directory")
    budget.add_argument("logs", nargs="*", help="Optional Claude Code JSONL session log paths")
    budget.add_argument("--memory-root", help="Original absolute memory directory when the snapshot was copied")
    budget.add_argument("--json", action="store_true", help="Print cli_output.v1 with the report under data")
    budget.set_defaults(func=cmd_budget, cli_kind="memory budget", emits_cli_output=True)

    ground = sub.add_parser("ground", help="Check explicitly recorded file, commit and GitHub references.")
    ground.add_argument("snapshot", help="Claude Code memory snapshot directory")
    ground.add_argument("--repo", type=Path, help="Local Git checkout whose HEAD is the file reference")
    ground.add_argument("--gh", action="store_true", help="Look up explicit GitHub issue and PR URLs via gh")
    ground.add_argument("--json", action="store_true", help="Print cli_output.v1 with the report under data")
    ground.set_defaults(func=cmd_ground, cli_kind="memory ground", emits_cli_output=True)

    probe = sub.add_parser("probe", help="Score recorded recall trials before and after a Dream pass.")
    probe.add_argument("recording", help="Path to matched trials in memory_probe.v1 JSON")
    probe.add_argument("--json", action="store_true", help="Print cli_output.v1 with the report under data")
    probe.set_defaults(func=cmd_probe, cli_kind="memory probe", emits_cli_output=True)
