# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run or replay sessions for the checklist's Usage measurement."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import save_artifact, stamp
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.utils import InputError


def _publish(args: argparse.Namespace, data: dict[str, Any], kind: str) -> None:
    path = args.out_dir / "agent-run.json" if kind == "agent run" else args.out
    payload = save_artifact("agent_run", data, path) if path else stamp("agent_run", data)
    rows = payload["sessions"]
    failed = any(r["verdict"] == "FAIL" for r in rows)
    incomplete = any(r["verdict"] == "INCONCLUSIVE" for r in rows)
    if args.json:
        cli_output.emit_leaf(kind, payload, status="partial" if incomplete else "complete",
                             verdict="fail" if failed else None if incomplete else "pass")
    else:
        for row in payload.get("pilot_usage", payload["usage"]):
            score = "INCONCLUSIVE" if row["usage"] is None else f"{row['usage']:.1f}"
            print(f"{row['agent']} ({row['arm']}) Usage {score}, scored {row['coverage']:.0%}")
        if path:
            print(f"Evidence written to {path}")
    if kind == "agent run":
        if failed:
            sys.exit(EXIT_FAILURE)
        if incomplete:
            sys.exit(EXIT_INCONCLUSIVE)


def _run(args: argparse.Namespace) -> None:
    from dokimi.agent_run.adapters import Route
    from dokimi.agent_run.runner import Agent, Run
    from dokimi.harnesses.tasks import discover_tasks

    if not args.tasks_root.is_dir():
        raise InputError("--tasks-root must be a task catalog directory")
    try:
        tasks = discover_tasks(args.tasks_root.resolve())
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot load tasks: {exc}") from exc
    if not tasks:
        raise InputError("no executable tasks under --tasks-root")
    agents = [Agent(*entry) for entry in args.agent]
    if len(set(agents)) != len(agents):
        raise InputError("each agent and model pair can be selected once")
    route = Route(args.route, args.endpoint, args.key_env)
    run = Run(tasks, agents, route, args.mode, args.reps, args.out_dir.resolve())
    _publish(args, run.execute(), "agent run")


def _replay(args: argparse.Namespace) -> None:
    from dokimi.agent_run.replay import replay

    _publish(args, replay(args.archive.resolve(), args.profile), "agent replay")


def _agent(value: str) -> tuple[str, str]:
    name, sep, model = value.partition("=")
    if not sep or not name or not model:
        raise argparse.ArgumentTypeError("expected AGENT=MODEL")
    return name, model


def register(sub, positive_int) -> None:
    root = sub.add_parser("agent", help="Measure how coding agents use a product")
    leaves = root.add_subparsers(dest="agent_cmd", required=True)
    run = leaves.add_parser("run", help="Run and independently check coding-agent sessions",
                            description="Exit 0 when all sessions pass, 1 on a checker failure, 2 for invalid input, "
                            "and 3 when evidence is inconclusive and no checker failed.")
    run.add_argument("--tasks-root", required=True, type=Path, help="External directory of executable tasks")
    run.add_argument("--agent", action="append", type=_agent, required=True, metavar="AGENT=MODEL",
                     help="Agent and route model. Repeat for multiple pairs. Built-ins: claude-code, codex")
    cli_flags.add(run, "reps", "--reps", type=positive_int, default=3, help="Sessions per task and agent (default 3)")
    run.add_argument("--mode", choices=("host", "docker", "harbor"), default="host",
                     help="Execute directly, via Dokimi's Docker harness, or via Harbor")
    run.add_argument("--route", choices=("litellm", "bedrock"), default="litellm", help="Model route for host mode")
    run.add_argument("--endpoint", help="Model API base URL for host mode")
    run.add_argument("--key-env", default="LITELLM_KEY", help="Environment variable holding the host route credential")
    cli_flags.add(run, "output", "--out-dir", type=Path, required=True, help="New directory for transcripts and results")
    cli_flags.add(run, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    run.set_defaults(func=_run, emits_cli_output=True, cli_kind="agent run")
    offline = leaves.add_parser("replay", help="Re-score an archived pilot without model calls",
                                description="Exit 0 when the archive was read and 2 for invalid pilot data.")
    offline.add_argument("archive", type=Path, help="Pilot archive directory holding axpilot/ or tkm/")
    offline.add_argument("--profile", choices=("sklearnex", "toolkit-manager"), required=True)
    cli_flags.add(offline, "output", "--out", type=Path, help="Write the session and Usage artifact")
    cli_flags.add(offline, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    offline.set_defaults(func=_replay, emits_cli_output=True, cli_kind="agent replay")
