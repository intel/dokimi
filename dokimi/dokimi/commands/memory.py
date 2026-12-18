# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""memory subcommand group: an agent's memory store as a subject (#728)."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.memory.snapshots import PathChanges, Retention


def _located(store_dir: str, name: str) -> str:
    """``name`` (a path in the store) as a path from the working directory where the store is under it, else absolute."""
    # a ``..`` after a symlink names the link target's parent, which only the filesystem knows (abspath folds it textually)
    root = Path(os.path.realpath(store_dir) if ".." in Path(store_dir).parts else os.path.abspath(store_dir))
    try:
        root = root.relative_to(Path.cwd())
    except ValueError:
        pass
    return (root / name).as_posix()


def _subjects(doc: dict, verdict: str | None, warn_gated: bool, store_dir: str) -> list[dict]:
    """One subject per memory file with a finding, named by its path in the store, at its findings' file and line.

    A finding's ``file`` is that path under ``store_dir`` (relative to the working directory when the store is
    inside it, else absolute), so an annotation lands on the file in a checkout and never depends on the directory
    it is rendered from.

    ``fail`` is an ``error`` finding, ``warn`` one too under ``--fail-on warn`` (the gate counts it) and a ``warn``
    otherwise, ``note`` an ``info``. The subject's verdict is the run's: ``pass`` only when the gate passed.
    """
    from dokimi import cli_output

    level = {"fail": "error", "warn": "error" if warn_gated else "warn", "note": "info"}
    by_file: dict[str, list[dict]] = {}
    for f in doc["findings"]:
        by_file.setdefault(f["file"], []).append(
            cli_output.finding(level[f["severity"]], f["rule"], f["message"], _located(store_dir, f["file"]), f["line"]))
    return [{"subject": name, "verdict": verdict, "findings": found} for name, found in by_file.items()]


def cmd_memory_lint(args: argparse.Namespace) -> None:
    """Deterministic checks of a memory directory; exit 1 when a finding is ``fail`` (or ``warn`` with --fail-on warn)."""
    from dokimi import cli_output
    from dokimi.memory import MemoryStoreError, read_claude_memory
    from dokimi.memory.lint import lint, render_text, report

    try:
        store = read_claude_memory(args.memory_dir)
    except (MemoryStoreError, OSError) as exc:
        raise InputError(str(exc)) from None
    doc = report(store, lint(store))
    bad = doc["counts"]["fail"] or (args.fail_on == "warn" and doc["counts"]["warn"])
    if args.json:
        reason = f"{doc['counts']['fail']} fail, {doc['counts']['warn']} warn under --fail-on {args.fail_on}" if bad else None
        verdict = None if bad else "pass"
        cli_output.emit_leaf("memory lint", doc, status="failed" if bad else "complete", reason=reason,
                             verdict=verdict, subjects=_subjects(doc, verdict, args.fail_on == "warn", args.memory_dir))
    else:
        print(render_text(doc))
    if bad:
        sys.exit(EXIT_FAILURE)


def _print_moves(moved: dict[str, list[str]]) -> None:
    for path, destinations in moved.items():
        print(f"Possible destinations for {path}: {', '.join(destinations)}")


def cmd_memory_brief(args: argparse.Namespace) -> None:
    """Prepare the notes and evidence needed for consolidation."""
    from dokimi import cli_output
    from dokimi.memory.snapshots import build_brief, compare, read_event, read_snapshot

    before, after = read_snapshot(args.before), read_snapshot(args.after)
    event = read_event(args.event, after) if args.event is not None else None
    doc = build_brief(args.after, after, compare(before, after), event)
    if args.json:
        cli_output.emit_leaf("memory brief", doc, reason=doc["reason"])
        return
    print(f"Mode {doc['mode']} ({doc['reason']})")
    print(f"{doc['file_count']} files, {doc['payload_bytes']} payload bytes")
    for path in doc["changed_paths"]:
        print(f"Changed {path}")
    for path in doc["missing_paths_for_review"]:
        print(f"Missing from AFTER {path}")
    _print_moves(doc["moved"])
    if event is not None and "note" in event:
        print(f"\n## Session evidence\n\n{event['note']}")
    for path, note in doc["notes"].items():
        print(f"\n## {path}\n\n{note}")


def cmd_memory_diff(args: argparse.Namespace) -> None:
    """Compare paths and optionally gate on exact preservation of protected content."""
    from dokimi import cli_output
    from dokimi.memory.snapshots import compare, read_protection, read_snapshot, retention

    before = read_snapshot(args.before)
    paths = read_protection(args.protect, before) if args.protect is not None else []
    after = read_snapshot(args.after)
    changes = compare(before, after)
    protected = retention(before, after, paths)
    bad = any(note["status"] == "review" for note in protected.values())
    if args.json:
        verdict = ("fail" if bad else "pass") if args.protect is not None else None
        cli_output.emit_leaf("memory diff", {**changes, "protected": protected},
                             status="failed" if bad else "complete", verdict=verdict,
                             reason="protected content needs review" if bad else None)
    else:
        _print_diff(changes, protected)
    if bad:
        sys.exit(EXIT_FAILURE)


def _print_diff(changes: PathChanges, protected: dict[str, Retention]) -> None:
    print(f"{len(changes['added'])} added, {len(changes['modified'])} modified, "
          f"{len(changes['removed'])} removed, {len(changes['moved'])} with move candidates")
    for label, paths in (("Added", changes["added"]), ("Modified", changes["modified"]), ("Removed", changes["removed"])):
        for path in paths:
            print(f"{label} {path}")
    _print_moves(changes["moved"])
    for path, note in protected.items():
        status = note["status"]
        locations = ", ".join(note["paths"])
        print(f"Protected {path}: {status}" + (f" ({locations})" if locations else ""))


def _snapshot_parser(mem_sub, name: str, command: Callable[[argparse.Namespace], None], help_text: str) -> argparse.ArgumentParser:
    parser = mem_sub.add_parser(name, help=help_text)
    parser.add_argument("before", metavar="BEFORE", help="Baseline memory snapshot directory")
    parser.add_argument("after", metavar="AFTER", help="Target memory snapshot directory")
    parser.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the report under data)")
    parser.set_defaults(func=command, emits_cli_output=True, cli_kind=f"memory {name}")
    return parser


def register(sub, positive_int) -> None:
    """Add the `memory` group for an agent's memory store."""
    mem_p = sub.add_parser("memory", help="An agent's memory store (Claude Code auto memory) as a subject.")
    mem_sub = mem_p.add_subparsers(dest="memory_cmd", required=True)
    from dokimi.commands import memory_dream, memory_observations

    memory_observations.register(mem_sub)
    memory_dream.register(mem_sub)
    lint_p = mem_sub.add_parser(
        "lint",
        help="Deterministic checks of a memory directory: index dead links, orphans and load limit, "
        "frontmatter fields and types, duplicate names, dangling [[wikilinks]], undated relative dates.",
    )
    lint_p.add_argument("memory_dir", help="The memory directory, e.g. ~/.claude/projects/<project>/memory")
    lint_p.add_argument("--fail-on", choices=("warn", "fail"), default="fail",
                        help="Exit 1 on a finding of this severity or worse (default fail)")
    lint_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the report under data)")
    lint_p.set_defaults(func=cmd_memory_lint, emits_cli_output=True, cli_kind="memory lint")

    brief_p = _snapshot_parser(mem_sub, "brief", cmd_memory_brief,
                               "Prepare consolidation context from two snapshots and optional session evidence.")
    brief_p.add_argument("--event", metavar="EVENT.json", help="JSON object with session evidence and optional scope")
    diff_p = _snapshot_parser(mem_sub, "diff", cmd_memory_diff,
                              "Compare memory snapshots and check whether protected contents survived.")
    diff_p.add_argument("--protect", metavar="PATHS.json",
                        help="JSON array of BEFORE paths. Exit 1 if any protected content needs review.")
