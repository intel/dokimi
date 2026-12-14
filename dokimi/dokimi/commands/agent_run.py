# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run or replay sessions for the checklist's Usage measurement."""

from __future__ import annotations

import argparse
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import save_artifact, stamp
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.agent_run.runner import Run
    from dokimi.harnesses.tasks import TaskSpec


def _live_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    calls = priced_calls = 0
    spent = 0.0
    for row in rows:
        price = row.get("cost_usd")
        turns = row.get("turns")
        count = turns if isinstance(turns, int) and not isinstance(turns, bool) and turns > 0 else 0
        if not count and (row.get("model_activity")
                          or any((row.get(key) or 0) > 0 for key in ("cost_usd", "tokens_in", "tokens_out"))):
            count = 1  # One observed call is a lower bound when the adapter cannot count the turns.
        calls += count
        if price is None or not count:
            continue
        try:
            total = spent + price
        except OverflowError:
            continue
        if math.isfinite(total):
            spent = total
            priced_calls += count
    return {"spent_usd": round(spent, 6), "calls": calls, "priced": priced_calls == calls if calls else None}


AGENT_RUN_FILE = "agent-run.json"


def _publish(args: argparse.Namespace, data: dict[str, Any], kind: str) -> None:
    live = kind == "agent run"
    path = args.out_dir / AGENT_RUN_FILE if live else args.out
    data = {**data, "generated_at": datetime.now(UTC).isoformat()}
    payload = save_artifact("agent_run", data, path) if path else stamp("agent_run", data)
    rows = payload["sessions"]
    helper_status = payload.get("helpers", {}).get("status")
    failed = helper_status == "FAIL" or any(r["verdict"] == "FAIL" for r in rows) or any(
        r["status"] == "FAIL" for r in data.get("controls", {}).get("tasks", [])
    )
    incomplete = helper_status == "INCONCLUSIVE" or any(r["verdict"] == "INCONCLUSIVE" for r in rows)
    if args.json:
        verdict = "fail" if failed else None if incomplete else "pass"
        cli_output.emit_leaf(kind, payload, status="partial" if live and incomplete else "complete",
                             verdict=verdict if live else None, cost=_live_cost(rows) if live else None)
    else:
        for row in payload.get("pilot_usage", payload["usage"]):
            score = "INCONCLUSIVE" if row["usage"] is None else f"{row['usage']:.1f}"
            print(f"{row['agent']}={row['model']} ({row['arm']}) Usage {score}, scored {row['coverage']:.0%}")
        if helper_status:
            print(f"Helper effect {helper_status}")
        if path:
            print(f"Evidence written to {path}")
    if live:
        if failed:
            sys.exit(EXIT_FAILURE)
        if incomplete:
            sys.exit(EXIT_INCONCLUSIVE)


def _load_tasks(path: Path) -> list[TaskSpec]:
    from dokimi.harnesses.tasks import discover_tasks, is_task_dir, load_task

    if not path.is_dir():
        raise InputError("--tasks must name a task directory or catalog")
    path = path.resolve()
    try:
        tasks = [load_task(path)] if is_task_dir(path) else discover_tasks(path)
    except (OSError, ValueError):
        raise InputError("cannot load executable tasks from --tasks") from None
    if not tasks:
        raise InputError("no executable tasks under --tasks")
    return tasks


def _run(args: argparse.Namespace) -> None:
    """``agent run`` in its run directory, ``--out-dir`` (docs/run-directories.md): the plan, a result.v1 status per
    session as it ends, agent-run.json beside the sessions; checked before any session runs."""
    from dataclasses import replace

    from dokimi.commands.harness_rundir import checked_dir, open_dir
    from dokimi.runs.harness_plan import agent_plan, record_session

    run = _prepared(args)
    run.validate()
    home = checked_dir(args.out_dir, [])
    with open_dir(home) as directory:
        directory.write_plan(agent_plan({task.name: task.path for task in run.tasks},
                                        [(agent.name, agent.model) for agent in run.agents],
                                        None if run.helpers is None else {h.name: h.root for h in run.helpers},
                                        repeats=run.repeats, route=_route(run)))
        directory.add_artifact("agent_run", home / AGENT_RUN_FILE)
        run = replace(run, output_made=True, on_session=lambda row: record_session(directory, row))
        _publish(args, run.execute(), "agent run")


def _route(run: Run) -> tuple[str, ...]:
    """What the sessions run under beyond the agent and model: the mode and the model route."""
    return run.mode, run.route.name, run.route.endpoint or "", run.route.key_env or ""


def _prepared(args: argparse.Namespace) -> Run:
    from dokimi.agent_run.adapters import Route
    from dokimi.agent_run.helpers import Helper
    from dokimi.agent_run.runner import Agent, Run

    tasks = _load_tasks(args.tasks)
    agents = [Agent(*entry) for entry in args.agent]
    if len(set(agents)) != len(agents):
        raise InputError("each agent and model pair can be selected once")
    route = Route(args.route, args.endpoint, args.key_env)
    if args.helper and args.arms != "base,assets":
        raise InputError("--helper needs --arms base,assets")
    helpers = tuple(Helper(name, Path(directory).resolve()) for name, directory in (args.helper or []))
    return Run(tasks, agents, route, args.mode, args.reps, args.out_dir.resolve(),
               helpers=helpers if args.arms == "base,assets" else None)


def _replay(args: argparse.Namespace) -> None:
    from dokimi.agent_run.replay import replay

    _publish(args, replay(args.archive.resolve(), args.profile), "agent replay")


def _agent(value: str) -> tuple[str, str]:
    name, sep, model = value.partition("=")
    if not sep or not name or not model:
        raise argparse.ArgumentTypeError("expected AGENT=MODEL")
    return name, model


def _helper(value: str) -> tuple[str, str]:
    name, sep, directory = value.partition("=")
    if not sep or not name or not directory:
        raise argparse.ArgumentTypeError("expected NAME=DIR")
    return name, directory


def register(sub, positive_int) -> None:
    root = sub.add_parser("agent", help="Measure how coding agents use a product")
    leaves = root.add_subparsers(dest="agent_cmd", required=True)
    run = leaves.add_parser("run", help="Run and independently check coding-agent sessions",
                            description="[paid] Exit 0 when controls, sessions and any helper gate pass, "
                            "1 on a checker, control or helper failure, 2 for invalid input, "
                            "and 3 when evidence is inconclusive and no checker failed.")
    cli_flags.add(run, "inputs", "--tasks", required=True, type=Path, help="External directory of executable tasks")
    cli_flags.add(run, "coding_agent", "--agent", action="append", type=_agent, required=True,
                  help="Agent and route model. Repeat for multiple pairs. Built-ins: claude-code, codex")
    cli_flags.add(run, "reps", "--reps", type=positive_int, default=3, help="Sessions per task and agent (default 3)")
    run.add_argument("--mode", choices=("host", "docker", "harbor"), default="host",
                     help="Execute directly, via Dokimi's Docker harness, or via Harbor")
    run.add_argument("--arms", choices=("base", "base,assets"), default="base",
                     help="Compare baseline Usage with each shipping helper")
    cli_flags.add(run, "usage_evidence", "--helper", action="append", type=_helper, metavar="NAME=DIR",
                  help="Shipping helper overlay for host mode. Repeat for multiple helpers.")
    cli_flags.add(run, "coding_agent", "--route", choices=("litellm", "bedrock"), default="litellm",
                  help="Model route for host mode")
    cli_flags.add(run, "coding_agent", "--endpoint", help="Model API base URL for host mode")
    cli_flags.add(run, "coding_agent", "--key-env",
                  help="Environment variable holding the host route credential (default for LiteLLM: LITELLM_KEY)")
    cli_flags.add(run, "output", "--out-dir", type=Path, required=True, help="Run directory: new or empty, it gets run.json, the plan, the result, "
                  "the transcripts and agent-run.json (docs/run-directories.md)")
    cli_flags.add(run, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    run.set_defaults(func=_run, emits_cli_output=True, cli_kind="agent run")
    offline = leaves.add_parser("replay", help="Re-score an archived pilot without model calls",
                                description="[free] Exit 0 when the archive was read and 2 for invalid pilot data.")
    offline.add_argument("archive", type=Path, help="Pilot archive directory holding axpilot/ or tkm/")
    cli_flags.add(offline, "coding_agent", "--profile", choices=("sklearnex", "toolkit-manager"), required=True,
                  help="Task profile used to score the archived sessions")
    cli_flags.add(offline, "output", "--out", type=Path, help="Write the session and Usage artifact")
    cli_flags.add(offline, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    offline.set_defaults(func=_replay, emits_cli_output=True, cli_kind="agent replay")
