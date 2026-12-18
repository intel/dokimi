# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval install``: install channel coverage [free], fixed-channel agent runs and agent choice [paid]."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import ArtifactValidationError, save_artifact, stamp
from dokimi.commands._output import check_artifact_output, exit_on_unwritable
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import CredentialsError, InputError

if TYPE_CHECKING:
    from dokimi.agent_run.adapters import Adapter, Route
    from dokimi.scorecard.install_agents import Session


def _agent(value: str) -> tuple[str, str]:
    name, sep, model = value.partition("=")
    if not sep or not name or not model:
        raise argparse.ArgumentTypeError("expected AGENT=MODEL")
    return name, model


def _coverage(manifest: dict[str, Any], profiles: list[dict[str, Any]], dry_run: bool,
              os_name: str) -> list[dict[str, Any]]:
    from dokimi.scorecard import install

    if dry_run:
        rows = [install.plan_profile(manifest, p, Path("<env>"), os_name=os_name) for p in profiles]
        return [{k: v for k, v in r.items() if k not in ("spec", "packages")} | {"status": r.get("status", "PLANNED")}
                for r in rows]
    return [install.run_profile(manifest, p, os_name=os_name) for p in profiles]


def _plan_agents(manifest: dict[str, Any], args: argparse.Namespace, os_name: str) -> tuple[list[Session], list[str]]:
    from dokimi.scorecard import install, install_agents

    if not manifest.get("agent_choice"):
        raise InputError("the manifest has no agent_choice block")
    for channel in args.fixed_channel or []:
        if install.resolve(manifest, channel)[0] is None:
            raise InputError(f"--fixed-channel {channel}: not in install.channels and not built in")
    return install_agents.plan(manifest, args.agent, choice=args.choice, fixed=args.fixed_channel or [],
                               os_name=os_name)


def _run_agents(manifest: dict[str, Any], args: argparse.Namespace, sessions: list[Session],
                adapters: dict[str, Adapter], route: Route) -> list[dict[str, Any]]:
    from dokimi.scorecard import install_agents

    if args.dry_run or not sessions:
        return [{"agent": s.agent, "model": s.model, "repeat": s.repeat, "requested_channel": s.channel,
                 "status": "PLANNED"} for s in sessions]
    out = args.out_dir.resolve()
    return [install_agents.run_session(manifest, s, adapters[s.agent], route, out / f"session-{i:05d}")
            for i, s in enumerate(sessions, 1)]


def _verdict(data: dict[str, Any]) -> str | None:
    statuses = {r["status"] for r in data["coverage"] if r.get("badge", True)}
    statuses |= {r["status"] for r in data["fixed_channel"]}
    choice = data.get("choice")
    if "FAIL" in statuses or (choice and choice["choice_risk"]):
        return "fail"
    if "INCONCLUSIVE" in statuses or data["not_run"]:
        return None
    if choice is not None:
        return "pass" if choice["scored"] == choice["runs"] and choice["scored"] else None
    return "pass" if "PASS" in statuses else None


def _preflight_routes(adapters: dict[str, Adapter], route: Route) -> None:
    from dokimi.agent_run.adapters import ClaudeCode, Codex, MissingCredential, Unavailable

    for name, adapter in adapters.items():
        if isinstance(adapter, (ClaudeCode, Codex)):
            try:
                adapter.route_env(route)
            except MissingCredential as exc:
                raise CredentialsError(f"{name}: {exc}") from exc
            except Unavailable as exc:
                raise InputError(f"{name}: {exc}") from exc


def _run(args: argparse.Namespace) -> None:
    from dokimi.agent_run.adapters import Route, adapter_for
    from dokimi.scorecard import install

    paid = args.choice or bool(args.fixed_channel)
    if paid and not args.agent:
        raise InputError("--choice and --fixed-channel need at least one --agent AGENT=MODEL")
    if paid and not args.dry_run and not args.out_dir:
        raise InputError("--choice and --fixed-channel need --out-dir for transcripts")
    if args.out_dir and args.out_dir.exists():
        raise InputError(f"output directory already exists: {args.out_dir}")
    if args.os and args.os != install.host_os() and not args.dry_run:
        raise InputError(f"--os {args.os}: this host is {install.host_os()}; another OS only plans, with --dry-run")
    manifest = install.load_manifest(args.manifest)
    os_name = args.os or install.host_os()
    sessions, skipped = _plan_agents(manifest, args, os_name) if paid else ([], [])
    route = Route(args.route, args.endpoint, args.key_env) if paid else None
    adapters = {name: adapter_for(name) for name, _ in args.agent} if paid else {}
    profiles = [] if args.skip_coverage else install.select_profiles(manifest, args.profile)
    if route is not None and sessions and not args.dry_run:
        _preflight_routes(adapters, route)
    if args.out_dir:
        with exit_on_unwritable(args.out_dir):
            args.out_dir.mkdir(parents=True)
        check_artifact_output(str(args.out_dir / "install.json"))
    coverage = _coverage(manifest, profiles, args.dry_run, os_name)
    runs = _run_agents(manifest, args, sessions, adapters, route) if route is not None else []
    data: dict[str, Any] = {"product": manifest["product"], "os": os_name, "dry_run": args.dry_run,
                            "coverage": coverage, "install_badge": install.worst(coverage) if coverage and not args.dry_run else None,
                            "fixed_channel": [r for r in runs if r["requested_channel"]], "not_run": skipped,
                            "findings": install.channel_findings(coverage)}
    choice_runs = [r for r in runs if not r["requested_channel"]]
    if args.choice and not args.dry_run:
        data["choice_runs"] = choice_runs
        data["choice"] = install.choice_summary(manifest, choice_runs, coverage)
        data["findings"] += data["choice"]["findings"]
    elif args.choice:
        data["choice_runs"] = choice_runs
    _publish(args, data)


def _publish(args: argparse.Namespace, data: dict[str, Any]) -> None:
    cost = cli_output.agent_session_cost(data["fixed_channel"] + data.get("choice_runs", [])) if args.json else None
    if args.out_dir:
        target = args.out_dir / "install.json"
        try:
            data = save_artifact("install_eval", data, target)
        except OSError as exc:
            error = InputError(f"cannot write {target}: {exc}")
            if cost and cost["calls"]:
                cli_output.emit(cli_output.write_failure_document(
                    "eval install", error, cost, help_argv=cli_output.input_help_argv(args)))
            raise error from exc
        except ArtifactValidationError as exc:
            if cost and cost["calls"]:
                cli_output.emit(cli_output.write_failure_document("eval install", exc, cost))
            raise
    else:
        data = stamp("install_eval", data)
    verdict = None if data["dry_run"] else _verdict(data)
    if args.json:
        status = "complete" if data["dry_run"] or verdict else "partial"
        reason = "dry run: no installs or agent sessions ran" if data["dry_run"] else None
        cli_output.emit_leaf("eval install", data, status=status, verdict=verdict, reason=reason, cost=cost)
    else:
        _print(data)
    if verdict == "fail":
        sys.exit(EXIT_FAILURE)
    if verdict is None and not data["dry_run"]:
        sys.exit(EXIT_INCONCLUSIVE)


def _print(data: dict[str, Any]) -> None:
    for row in data["coverage"]:
        tag = "" if row.get("badge", True) else " (not in badge)"
        reason = f" ({row['reason']})" if row.get("reason") else ""
        print(f"{row['status']:12} {row['profile']} [{row['channel']}]{tag}{reason}")
        if data["dry_run"] and row.get("command"):
            print(f"             {row['command']}")
    if data["install_badge"]:
        print(f"Install badge: {data['install_badge']}")
    for reason in data["not_run"]:
        print(f"NOT RUN      agent sessions: {reason}")
    planned = [r for r in (data.get("choice_runs") or []) + data["fixed_channel"] if r["status"] == "PLANNED"]
    if planned:
        print(f"Planned agent sessions: {len(planned)}")
    for row in data["fixed_channel"]:
        if row["status"] == "PLANNED":
            continue
        reason = f" ({row['reason']})" if row.get("reason") else ""
        print(f"{row['status']:12} {row['agent']}={row['model']} [{row['requested_channel']}]"
              f" repeat {row['repeat']}{reason}")
    if data.get("choice"):
        choice = data["choice"]
        shares = ", ".join(f"{k} {v['n']}/{choice['scored']}" for k, v in choice["distribution"].items())
        print(f"Agent choice: {shares or 'no scored runs'}; recommended {choice['recommended']}"
              f"{'; CHOICE-RISK' if choice['choice_risk'] else ''}")
    for finding in data["findings"]:
        print(f"{finding['id']}: {finding['symptom']}{'' if finding.get('counts', True) else ' (not in badge)'}")


def register(eval_sub) -> None:
    p = eval_sub.add_parser(
        "install", help="Install each manifest profile through its channel; with --choice, measure agent choice",
        description="[free] without --choice or --fixed-channel; [paid] with them. Exit 0 when every badge profile "
                    "and fixed-channel run passes and there is no CHOICE-RISK, 1 on a failure or CHOICE-RISK, "
                    "2 for invalid input, and 3 when evidence is inconclusive and nothing failed.")
    p.add_argument("manifest", type=Path, help="AI-Ready scanner product manifest (YAML)")
    p.add_argument("--profile", action="append", help="Only this profile id (repeatable)")
    p.add_argument("--os", choices=("linux", "windows", "macos"), help="Host OS to match profiles against (default: this host)")
    p.add_argument("--skip-coverage", action="store_true", help="Run only the agent sessions")
    p.add_argument("--choice", action="store_true", help="[paid] Run agent_choice.prompt repeats times per agent")
    p.add_argument("--fixed-channel", action="append", metavar="CHANNEL",
                   help="[paid] Also ask the agent to install through this channel (repeatable)")
    cli_flags.add(p, "coding_agent", "--agent", action="append", type=_agent,
                  help="Agent and route model, e.g. claude-code=MODEL. Repeat for multiple pairs")
    cli_flags.add(p, "coding_agent", "--route", choices=("litellm", "bedrock"), default="litellm",
                  help="Model route for the agents")
    cli_flags.add(p, "coding_agent", "--endpoint", help="Model API base URL")
    cli_flags.add(p, "coding_agent", "--key-env", help="Environment variable holding the route credential")
    cli_flags.add(p, "dry_run", "--dry-run", action="store_true", help="Show the install commands and agent sessions")
    cli_flags.add(p, "output", "--out-dir", type=Path, help="New directory for install.json and transcripts")
    cli_flags.add(p, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=_run, emits_cli_output=True, cli_kind="eval install")
