# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Checker controls and Usage task authoring commands."""

from __future__ import annotations

import os
import sys
from argparse import Action, ArgumentParser, Namespace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.harnesses.tasks import TaskSpec


def _control_tasks(args: Namespace) -> list[TaskSpec]:
    from dokimi.harnesses.tasks import discover_tasks, is_task_dir, load_task

    root = Path(args.source).resolve()
    try:
        tasks = [load_task(root)] if is_task_dir(root) else discover_tasks(root)
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot load executable eval controls: {exc}") from exc
    if args.task:
        wanted = set(args.task)
        tasks = [task for task in tasks if task.name in wanted]
        if wanted - {task.name for task in tasks}:
            raise InputError("--task includes an unknown executable task")
    if not tasks:
        raise InputError("no executable tasks under SOURCE")
    return tasks


class StoreExplicitOption(Action):
    """Preserve the default while tracking a flag the caller explicitly passed."""

    def __call__(self, parser: ArgumentParser, namespace: Namespace, values: Any,
                 option_string: str | None = None) -> None:
        setattr(namespace, self.dest, values)
        setattr(namespace, f"{self.dest}_set", True)


def configure_check_options(parser: ArgumentParser) -> None:
    """Record the self-check options ignored by --schema-only and --controls."""
    schema_kept = {"schema_only", "json", "fail_on", "help", "manifest", "manifest_file", "cache_dir"}
    schema_refused = tuple((action.option_strings[0], action.dest, action.default) for action in parser._actions
                           if action.option_strings and action.dest not in schema_kept)
    kept = {"controls", "task", "out", "json", "mode", "help"}
    refused: list[tuple[str, str, Any]] = []
    for action in parser._actions:
        if action.option_strings and action.dest not in kept:
            dest, default = ((f"{action.dest}_set", False) if isinstance(action, StoreExplicitOption)
                             else (action.dest, action.default))
            refused.append((action.option_strings[0], dest, default))
    # Refuse explicit phase timeouts in either mode, including the default durations.
    explicit_timeout = ("--timeout", "timeout_set", False)
    parser.set_defaults(schema_refused=(*schema_refused, explicit_timeout),
                        controls_refused=(*refused, explicit_timeout))


def control_check(args: Namespace) -> None:
    from dokimi.agent_run.controls import check_controls, refuse_control_output

    if args.schema_only or args.fail_on:
        raise InputError("--controls cannot be combined with --schema-only or --fail-on")
    for opt, dest, default in args.controls_refused:
        if getattr(args, dest, default) != default:
            raise InputError(f"{opt} is for the self-check, which --controls skips")
    tasks = _control_tasks(args)
    path = Path(args.out) / "eval-controls.json"
    refuse_control_output(path, [task.path for task in tasks], "--out-dir")
    report = check_controls(tasks, args.mode or "host")
    try:
        data = save_artifact("eval_controls", report, path)
    except OSError as exc:
        raise InputError(f"cannot write --out-dir {args.out}: {exc.strerror or exc}") from exc
    statuses = {row["status"] for row in data["tasks"]}
    if args.json:
        cli_output.emit_leaf("eval check", data, status="partial" if "INCONCLUSIVE" in statuses else "complete",
                             verdict="fail" if "FAIL" in statuses else None if "INCONCLUSIVE" in statuses else "pass")
    else:
        for row in data["tasks"]:
            print(f"{row['status']} {row['task']}")
        print(f"Evidence written to {path}")
    if "FAIL" in statuses:
        sys.exit(EXIT_FAILURE)
    if "INCONCLUSIVE" in statuses:
        sys.exit(EXIT_INCONCLUSIVE)


def _propose(args: Namespace) -> None:
    from dokimi.agent_run.authoring import propose
    from dokimi.eval_coverage import load_graph, read_eval_rows, unread_evals_notes
    from dokimi.eval_coverage_map import covered_nodes, default_map_path

    if args.map and not args.evals:
        raise InputError("--map is read only with --evals: the map says which needs the existing evals cover")
    if args.map:  # only the default map may be absent: a given one is an input (docs/quickstart.md, "Exit codes")
        try:
            os.stat(args.map)
        except OSError as exc:
            raise InputError(f"cannot read --map {args.map}: {exc.strerror or exc}") from exc
    try:
        graph = load_graph(args.graph)
        covered: set[str] = set()
        if args.evals:
            if not args.evals.exists():
                raise FileNotFoundError(args.evals)
            map_path = args.map or default_map_path(args.graph)
            eval_rows = read_eval_rows(args.evals, graph_path=args.graph, map_path=map_path)
            for note in unread_evals_notes(args.evals):
                print(f"Warning: {note}", file=sys.stderr)
            covered = covered_nodes(graph, eval_rows, map_path)
        rows = propose(graph, covered, args.out_dir, args.group)
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot draft Usage tasks: {exc}") from exc
    if args.json:
        cli_output.emit_leaf("eval tasks propose", {"drafts": rows})
    else:
        print(f"Wrote {len(rows)} draft task(s) to {args.out_dir}")


def _interview(args: Namespace) -> None:
    try:
        data: dict[str, Any] = load_artifact("answer_key", args.answers)
        rejected = args.out.with_name(args.out.name + ".rejected")
        overwrites_answers = rejected.resolve() == args.answers.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot read owner answers or resolve the output: {exc}") from exc
    if overwrites_answers:
        raise InputError(f"--out would overwrite or remove the owner answers: {args.answers}")
    ids = [q["id"] for q in data["questions"]]
    if len(set(ids)) != len(ids):
        raise InputError("owner question ids must be unique")
    try:
        data = save_artifact("answer_key", data, args.out)
    except OSError as exc:
        raise InputError(f"cannot write --out {args.out}: {exc.strerror or exc}") from exc
    if args.json:
        cli_output.emit_leaf("eval tasks interview", data)
    else:
        print(f"Saved {len(ids)} owner questions and {len(data['tasks'])} task descriptions to {args.out}")


def register(sub) -> None:
    from dokimi.agent_run.scoring import GROUP_WEIGHTS

    draft = sub.add_parser("propose", help="Draft synthetic Usage tasks for uncovered need nodes",
                           description="[free] Exit 0 when drafts are written or 2 for invalid input.")
    draft.add_argument("--graph", required=True, type=Path, help="Frozen need graph")
    cli_flags.add(draft, "usage_evidence", "--evals", type=Path, help="Existing eval catalog; the mapped needs of its evals are covered (see eval coverage)")
    cli_flags.add(draft, "usage_evidence", "--group", choices=tuple(GROUP_WEIGHTS), default="Core", help="Initial Usage group for the drafts")
    draft.add_argument("--map", type=Path, default=None,
                       help="The coverage-map.json that eval coverage --map wrote (default: beside the graph)")
    draft.add_argument("--out-dir", required=True, type=Path, help="New directory for drafts")
    draft.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    draft.set_defaults(func=_propose, emits_cli_output=True, cli_kind="eval tasks propose")
    interview = sub.add_parser("interview", help="Validate and collect a product owner's answer key",
                               description="[free] Exit 0 on a completed answer key or 2 for invalid owner answers.")
    interview.add_argument("--answers", required=True, type=Path, help="Owner answers as answer_key.v1 JSON")
    interview.add_argument("--out", required=True, type=Path, help="Write the validated answer key")
    interview.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    interview.set_defaults(func=_interview, emits_cli_output=True, cli_kind="eval tasks interview")
