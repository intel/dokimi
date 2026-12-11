# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""memory subcommand group: an agent's memory store as a subject (#728)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError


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


def register(sub, positive_int) -> None:
    """Add the `memory` group: check an agent's memory store. No LLM call."""
    mem_p = sub.add_parser("memory", help="An agent's memory store (Claude Code auto memory) as a subject. No LLM call.")
    mem_sub = mem_p.add_subparsers(dest="memory_cmd", required=True)
    from dokimi.commands import memory_observations

    memory_observations.register(mem_sub)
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
