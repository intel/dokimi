# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run or replay sessions for the checklist's Usage measurement."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import save_artifact, stamp
from dokimi.cli_output import agent_session_cost as _live_cost
from dokimi.cli_types import positive_usd
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.agent_run.runner import Run
    from dokimi.harnesses.tasks import TaskSpec

_PRICED_TRACE = "claude-stream-json"  # the one trace format that carries the session's cost


def _unmetered(args: argparse.Namespace, rows: list[dict[str, Any]], cost: dict[str, Any] | None) -> str | None:
    """Why the spend under ``--max-usd`` is unknown though every session finished (the last one reported no cost), or None."""
    cap = getattr(args, "max_usd", None)
    if cap is None or cost is None or cost["priced"] is not False:
        return None
    return (f"all {len(rows)} sessions finished, but one used a model and reported no cost, so the spend "
            f"under --max-usd {cap:g} is unknown. Usage and helper effect are scored; drop --max-usd to run unmetered")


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
    stopped = payload.get("partial")
    cost = _cost_under_cap(args, rows) if live else None
    unmetered = _unmetered(args, rows, cost) if stopped is None else None
    message = stopped["message"] if stopped is not None else unmetered
    incomplete = (helper_status == "INCONCLUSIVE" or any(r["verdict"] == "INCONCLUSIVE" for r in rows)
                  or message is not None)
    if args.json:
        verdict = "fail" if failed else None if incomplete else "pass"
        if message is not None:
            cli_output.emit(_stop_document(kind, payload, failed, verdict, cost, path, message))
        else:
            cli_output.emit_leaf(kind, payload, status="partial" if live and incomplete else "complete",
                                 verdict=verdict if live else None, cost=cost)
    else:
        _print_summary(payload, helper_status, stopped, unmetered, path)
    if live:
        if failed:
            sys.exit(EXIT_FAILURE)
        if incomplete:
            sys.exit(EXIT_INCONCLUSIVE)


def _print_summary(payload: dict[str, Any], helper_status: str | None, stopped: dict[str, Any] | None,
                   unmetered: str | None, path: Path | None) -> None:
    for row in payload.get("pilot_usage", payload["usage"]):
        score = "INCONCLUSIVE" if row["usage"] is None else f"{row['usage']:.1f}"
        print(f"{row['agent']}={row['model']} ({row['arm']}) Usage {score}, scored {row['coverage']:.0%}")
    if helper_status:
        print(f"Helper effect {helper_status}")
    if stopped is not None:
        print(f"Stopped: {stopped['message']} ({stopped['sessions_done']} of {stopped['sessions_planned']} "
              "sessions finished; usage and helper effect are not scored)", file=sys.stderr)
    elif unmetered is not None:
        print(f"Spend unknown: {unmetered}", file=sys.stderr)
    if path:
        print(f"Evidence written to {path}")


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
    session as it ends, agent-run.json beside the sessions; checked before any session runs. A run a cap stopped
    ends ``incomplete`` with the cap as its stop, and exits as :func:`_publish` says."""
    from dokimi.commands.harness_rundir import checked_dir, open_dir
    from dokimi.runs.harness_plan import agent_plan, record_session
    from dokimi.spend import SpendCapReached

    run = _capped(args, _prepared(args))
    if run is None:
        return
    run.validate()
    home = checked_dir(args.out_dir, [])
    exited: list[SystemExit] = []
    try:
        with open_dir(home) as directory:
            directory.write_plan(agent_plan({task.name: task.path for task in run.tasks},
                                            [(agent.name, agent.model) for agent in run.agents],
                                            None if run.helpers is None else {h.name: h.root for h in run.helpers},
                                            repeats=run.repeats, route=_route(run)))
            directory.add_artifact("agent_run", home / AGENT_RUN_FILE)
            run = replace(run, output_made=True, on_session=lambda row: record_session(directory, row))
            _publish_stopped(args, run.execute(), exited)
    except SpendCapReached:
        if not exited:
            raise
        raise exited[0] from None


def _publish_stopped(args: argparse.Namespace, data: dict[str, Any], exited: list[SystemExit]) -> None:
    """:func:`_publish` the run; a run a cap stopped (``partial``) keeps the exit in ``exited`` and raises the stop
    as a :class:`SpendCapReached`, so its run directory records the reason (``spend_cap``, ``no_price``, ``call_cap``)."""
    from dokimi.spend import SpendCapReached

    stopped = data.get("partial")
    try:
        _publish(args, data, "agent run")
    except SystemExit as exc:
        if stopped is None:
            raise
        exited.append(exc)
        raise SpendCapReached(stopped["message"], reason=stopped["reason"]) from None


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


def _price_refusal(adapters: dict[str, Any], max_usd: float) -> str | None:
    """Why ``--max-usd`` cannot be enforced on these host agents before any session, or None.

    Only a Claude stream carries ``total_cost_usd``: a Codex or Copilot transcript has no price at all.
    """
    unpriced = sorted(name for name, adapter in adapters.items() if adapter.trace_format != _PRICED_TRACE)
    if not unpriced:
        return None
    return (f"--max-usd {max_usd:g} cannot be enforced on {', '.join(unpriced)}: its transcript reports no "
            "price per session. Cap the run with --max-calls N (sessions) instead, or use claude-code")


def _spend_stop(max_usd: float | None, max_calls: int | None) -> Any:
    """Check the finished sessions' unrounded cost and count before starting another session."""
    if max_usd is None and max_calls is None:
        return None

    def stop(rows: list[dict[str, Any]]) -> tuple[str, str] | None:
        if not rows:
            return None
        if max_usd is not None:
            cost = cli_output.sum_agent_session_cost(rows)
            if cost["priced"] is False:
                return ("no_price", f"the run stopped on a finished session with no known cost, so --max-usd "
                        f"cannot be enforced (--max-calls can); stopped after {len(rows)} sessions. "
                        "Drop --max-usd to run unmetered")
            if not cost["spent_usd"] < max_usd:  # a cap that is not a number stops the run, it never lets it go on
                return ("spend_cap", f"spend cap reached: ${cost['spent_usd']:.2f} of ${max_usd:.2f} after "
                        f"{len(rows)} sessions. Raise --max-usd, or run fewer sessions "
                        "(a lower --reps, fewer --agent or tasks)")
        if max_calls is not None and len(rows) >= max_calls:
            return ("call_cap", f"session cap reached: {len(rows)} of {max_calls} sessions made. "
                    "Raise --max-calls, or run fewer sessions (a lower --reps, fewer --agent or tasks)")
        return None

    return stop


def _capped(args: argparse.Namespace, run: Any) -> Any:
    """``run`` with its caps; None after ``--dry-run``, which starts no session and makes no directory."""
    if args.max_usd is not None and (refusal := _price_refusal(run.validate(), args.max_usd)):
        raise InputError(refusal)
    if args.dry_run:
        _dry_run(args, run)
        return None
    return replace(run, before_session=_spend_stop(args.max_usd, args.max_calls))


def _dry_run(args: argparse.Namespace, run: Any) -> None:
    """Print the planned sessions and the controls a real run would check; validate the inputs, start nothing."""
    from dokimi.commands.harness_rundir import checked_dir

    run.validate()
    checked_dir(args.out_dir, [])  # the run directory a run would open: new or empty, nothing made
    cells = run.planned()
    arms = run.arm_names()
    names = [task.name for task in run.tasks]
    agents = [f"{agent.name}={agent.model}" for agent in run.agents]
    controls = {"mode": "host" if run.mode == "host" else "docker", "tasks": names}
    data = {"dry_run": True, "sessions": len(cells), "tasks": names, "agents": agents, "repeats": run.repeats,
            "arms": arms, "controls": controls}
    if args.json:
        cli_output.emit_estimate("agent run", data, cap_usd=args.max_usd)
        return
    print(f"Planned sessions: {len(cells)} = {len(names)} tasks x {len(agents)} agents x {run.repeats} repeats "
          f"x {len(arms)} arms ({', '.join(arms)}).")
    print(f"Controls checked first ({controls['mode']}): {', '.join(names)}. A dry run starts no session and "
          "writes nothing.")


def _cost_under_cap(args: argparse.Namespace, rows: list[dict[str, Any]]) -> dict[str, Any]:
    cost = _live_cost(rows)
    cap = getattr(args, "max_usd", None)
    if cap is None:
        return cost
    return cli_output.cost_of(spent_usd=cost["spent_usd"], calls=cost["calls"], cap_usd=cap, priced=cost["priced"])


def _stop_document(kind: str, payload: dict[str, Any], failed: bool, verdict: str | None,
                   cost: dict[str, Any] | None, path: Path | None, message: str) -> dict[str, Any]:
    """The document of a run a cap stopped: exit 3 is ``budget_stopped``; a checker failure keeps exit 1 and status ``partial``."""
    code = EXIT_FAILURE if failed else EXIT_INCONCLUSIVE
    limit = cli_output.limit_code_of(payload)
    doc = cli_output.stop_document(kind, payload, SystemExit(code), limit_code=limit, reason=message,
                                   verdict=verdict, cost=cost, artifacts={"out": str(path)} if path else None)
    if failed:
        doc["limits"] = [{"code": limit, "text": message}]
    return doc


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
    cli_flags.add(run, "spend", "--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                  help="Stop before the next session once the finished sessions have cost this much (USD; a "
                       "running session can overshoot it). A finished session that used a model and reported no "
                       "cost also stops it. With --mode host, refused before any session on an agent whose "
                       "transcript reports no price (codex): use --max-calls. Default: no cap")
    cli_flags.add(run, "spend", "--max-calls", type=positive_int, default=None, dest="max_calls", metavar="N",
                  help="Stop before the (N+1)th session: the unit is a session (one task, agent, repeat and arm), "
                       "not a model call. Needs no price. Default: no cap")
    cli_flags.add(run, "dry_run", "--dry-run", action="store_true",
                  help="Print the planned sessions and the controls that would be checked; start no session and "
                       "make no --out-dir")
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
