# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Publish AI-Ready findings and run the retest listed on one finding."""

from __future__ import annotations

import json
from argparse import Namespace, _SubParsersAction
from datetime import UTC, datetime
from pathlib import Path
from shlex import join
from typing import Any

from dokimi import cli_flags, cli_output, process
from dokimi.artifacts import load_artifact, save_artifact, stamp, validate_artifact
from dokimi.commands._output import write_report_text
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_INFRA, EXIT_INVALID, EXIT_USAGE
from dokimi.files import InputError, read_json_input


def _collect_observations(args: Namespace, previous: dict | None) -> dict:
    from dokimi.scorecard.findings import with_agent_evidence
    from dokimi.scorecard.record_findings import with_recorded_findings

    current = read_json_input(args.observations)
    current.setdefault("findings", [])
    if args.agents:
        run = load_artifact("agent_run", args.agents)
        path = args.agents.resolve()
        current = with_agent_evidence(current, run, path)
        current = with_recorded_findings(current, "agent_run", run, path, previous)
    for kind, path in (("release_check", args.release), ("choice_scan", args.choice)):
        if path:
            current = with_recorded_findings(current, kind, load_artifact(kind, path), path.resolve(), previous)
    return current


def _build_findings(args: Namespace) -> None:
    from dokimi.scorecard.findings import compile_findings, issue_drafts, markdown

    try:
        previous = load_artifact("findings", args.previous) if args.previous else None
        report = compile_findings(_collect_observations(args, previous), previous)
        validate_artifact("findings", stamp("findings", report))
    except InputError:
        raise
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError):
        raise InputError("cannot read valid findings inputs") from None
    try:
        args.out_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise InputError("--out-dir must be a new directory") from exc
    except OSError:
        raise InputError(f"cannot create output directory {args.out_dir}") from None
    try:
        write_report_text(args.out_dir / "findings.md", markdown(report, directory=args.out_dir))
        if args.issue_drafts:
            drafts = cli_output.envelope("scorecard export-findings", run_id=cli_output.current_run_id(),
                                         data={"issues": issue_drafts(report, directory=args.out_dir)})
            write_report_text(args.out_dir / "issue-drafts.json", json.dumps(drafts, indent=2) + "\n")
        result = save_artifact("findings", report, args.out_dir / "findings.json")
    except OSError as exc:
        raise InputError(f"cannot write findings in {args.out_dir}") from exc
    if args.json:
        cli_output.emit_leaf("scorecard findings", result)
    else:
        print(f"Wrote {len(result['findings'])} findings to {args.out_dir}")


def _recheck(args: Namespace) -> None:
    if not args.cwd.is_dir():
        raise InputError("--cwd must name an existing directory")
    try:
        report = load_artifact("findings", args.findings)
    except (OSError, ValueError):
        raise InputError("cannot read a valid findings.v1 report") from None
    row = next((item for item in report["findings"] if item["id"] == args.id), None)
    if row is None:
        raise InputError("finding ID was not found")
    result, code, cost = _recheck_result(args, row, report)
    if args.json:
        status = {EXIT_FAILURE: "failed", EXIT_INCONCLUSIVE: "partial"}.get(code, "complete")
        cli_output.emit_leaf("recheck", result, verdict=None if args.dry_run else result["status"].lower(),
                             status=status, cost=cost)
    else:
        argv = result.get("command")
        target = join(argv) if argv else json.dumps(result.get("selector"), sort_keys=True)
        print(f"{args.id} {result['status']} · {target}")
        if "record" in result:
            print(f"Evidence written to {result['record']}")
    if code:
        raise SystemExit(code)


def _recheck_result(args: Namespace, row: dict, report: dict) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
    result: dict[str, Any] = {"id": args.id, "status": "DRY RUN"}
    if argv := row["retest"]:
        result["command"] = argv
    if selector := row.get("selector"):
        result["selector"] = selector
    if not args.answer_key and any((args.judge, args.web_route, args.web_key_env, args.notes)):
        raise InputError("Choice recheck options require --answer-key")
    if not args.tasks and any((args.agent_mode, args.route, args.endpoint, args.key_env, args.helper, args.out_dir)):
        raise InputError("agent recheck options require --tasks")
    code = 0
    cost = None
    if not args.dry_run:
        status, cost = _recheck_status(args, row, report)
        if args.tasks:
            result["record"] = str(args.out_dir / "agent-run.json")
        code = {"PASS": 0, "FAIL": EXIT_FAILURE, "INCONCLUSIVE": EXIT_INCONCLUSIVE}[status]
        result.update(status=status)
    return result, code, cost


def _recheck_status(args: Namespace, row: dict, report: dict) -> tuple[str, dict[str, Any] | None]:
    from dokimi.agent_run.checker import SYSTEM_ENV
    from dokimi.scorecard.record_findings import recorded_verdict, verify_release_item

    if args.evidence:
        if not (selector := row.get("selector")):
            raise InputError("this finding has no evidence selector")
        return recorded_verdict(row, report, load_artifact(selector["kind"], args.evidence)), None
    if args.release_spec:
        spec = load_artifact("release_check_spec", args.release_spec)
        return verify_release_item(row, report, spec, args.release_spec.resolve().parent), None
    if args.answer_key:
        return _run_choice_recheck(args, row, report)
    if args.tasks:
        return _run_agent_recheck(args, row, report)
    if argv := row["retest"]:
        return _execute(argv, args.cwd, (*SYSTEM_ENV, *args.pass_env)), None
    raise InputError("supply --evidence, --release-spec, --answer-key, --tasks or a trusted retest command")


def _run_choice_recheck(args: Namespace, finding: dict, report: dict) -> tuple[str, dict[str, Any]]:
    from dokimi.commands.scan_choice import _input_artifact, _notes, _web_config
    from dokimi.scorecard.choice import Scan
    from dokimi.scorecard.record_findings import verify_choice_cells

    if not args.judge:
        raise InputError("--answer-key requires an independent --judge")
    web, keys = _web_config(args.web_route or [], args.web_key_env or [])
    key = _input_artifact("answer_key", args.answer_key)
    notes = _notes(args.notes)
    notes.pop("human_reviews", None)
    scan = Scan(key, [], args.judge, [], 0, web, keys, 1, notes)
    status, spend = verify_choice_cells(finding, report, scan)
    return status, cli_output.cost_of(spent_usd=spend.spent_usd, calls=spend.calls,
                                      priced=False if spend.unpriced_calls else None)


def _run_agent_recheck(args: Namespace, finding: dict, report: dict) -> tuple[str, dict[str, Any]]:
    from dokimi.agent_run.adapters import Route
    from dokimi.agent_run.helpers import Helper
    from dokimi.agent_run.runner import Agent, Run
    from dokimi.commands.agent_run import _live_cost, _load_tasks
    from dokimi.scorecard.record_findings import agent_retest_cells, recorded_verdict

    if not args.out_dir:
        raise InputError("--tasks requires --out-dir")
    task, arm, selected = agent_retest_cells(finding)
    tasks = [spec for spec in _load_tasks(args.tasks) if spec.name == task]
    if len(tasks) != 1 or (report.get("component") and tasks[0].metadata.get("component") != report["component"]):
        raise InputError("--tasks must contain a unique task matching the finding's task and component")
    helpers = (Helper(args.helper[0], Path(args.helper[1]).resolve()),) if args.helper else ()
    if (helpers[0].name if helpers else "base") != arm:
        raise InputError("--helper must match the finding's recorded arm")
    cells = tuple((task, Agent(agent, model), repeat, arm) for agent, model, repeat in selected)
    agents = list(dict.fromkeys(cell[1] for cell in cells))
    route = Route(args.route or "litellm", args.endpoint, args.key_env)
    run = Run(tasks, agents, route, args.agent_mode or "host", max(cell[2] for cell in cells),
              args.out_dir.resolve(), helpers=helpers or None)
    data = run.execute(cells=cells)
    save_artifact("agent_run", {**data, "generated_at": datetime.now(UTC).isoformat()}, run.output / "agent-run.json")
    return recorded_verdict(finding, report, data), _live_cost(data["sessions"])


def _execute(argv: list[str], cwd: Path, allow: tuple[str, ...]) -> str:
    try:
        result = process.run(argv, cwd=cwd, timeout=900, env=process.Env.only(allow), capture_limit=0)
    except OSError:
        return "INCONCLUSIVE"
    if result.timed_out or result.returncode in (EXIT_USAGE, EXIT_INCONCLUSIVE, EXIT_INVALID, EXIT_INFRA):
        return "INCONCLUSIVE"
    return "PASS" if result.ok else "FAIL"


def _export(args: Namespace) -> None:
    from dokimi.scorecard.github_findings import export

    result = export(load_artifact("findings", args.findings), args.repo, args.publish, runner=process.run,
                    directory=args.findings.resolve().parent)
    if args.json:
        cli_output.emit_leaf("scorecard export-findings", result, status=result["status"])
    else:
        for issue in result["issues"]:
            print(f"{issue['status']} {issue['title']} {issue.get('url', '')}".rstrip())
        if result.get("reason"):
            print(result["reason"])
    if result["status"] == "partial":
        raise SystemExit(EXIT_INCONCLUSIVE)


def register_findings(leaves: _SubParsersAction) -> None:
    parser = leaves.add_parser("findings", help="Group and publish findings from recorded observations",
                               description="[free] Exit 0 when written and 2 for invalid input.")
    parser.add_argument("observations", type=Path, help="Product, profile and optional observations JSON")
    cli_flags.add(parser, "findings", "--previous", type=Path, help="Previous findings.json for the same product and component")
    cli_flags.add(parser, "scorecard", "--agents", type=Path, help="Extract findings and link observations from agent_run.v1")
    cli_flags.add(parser, "scorecard", "--release", type=Path, help="Extract findings from a release_check.v1 record")
    cli_flags.add(parser, "scorecard", "--choice", type=Path, help="Extract findings from a choice_scan.v1 record")
    cli_flags.add(parser, "output", "--out-dir", type=Path, required=True, help="Write JSON and Markdown to this new directory")
    cli_flags.add(parser, "findings", "--issue-drafts", action="store_true", help="Export local draft issues for blockers and major findings")
    cli_flags.add(parser, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=_build_findings, emits_cli_output=True, cli_kind="scorecard findings")
    exporter = leaves.add_parser("export-findings", help="Preview or publish findings as GitHub issues",
                                 description="[free] Dry-run by default. Exit 0 on success, 2 for invalid input "
                                             "and 3 if GitHub publication cannot be confirmed.")
    cli_flags.add(exporter, "findings", "--findings", type=Path, required=True, help="Findings report to export")
    exporter.add_argument("--repo", required=True, help="GitHub OWNER/REPO for product findings")
    cli_flags.add(exporter, "findings", "--publish", action="store_true", help="Create issues through an authenticated GitHub CLI")
    cli_flags.add(exporter, "output", "--json", action="store_true", help="Print drafts or issue URLs as cli_output.v1")
    exporter.set_defaults(func=_export, emits_cli_output=True, cli_kind="scorecard export-findings")


def register_recheck(sub: _SubParsersAction) -> None:
    from dokimi.commands.agent_run import _helper
    from dokimi.commands.scan_choice import _pair

    parser = sub.add_parser("recheck", help="Run one recorded retest",
                            description="[free] Evidence or release checks. [paid] Live agent or Choice retests. "
                                        "Use trusted inputs. "
                                        "Exit 0 on pass or dry run, 1 on failure, "
                                        "2 for invalid input and 3 when the retest is inconclusive.")
    parser.add_argument("id", help="Stable finding identifier")
    cli_flags.add(parser, "findings", "--findings", type=Path, required=True, help="Trusted findings.json with the recorded command")
    inputs = parser.add_mutually_exclusive_group()
    cli_flags.add(inputs, "findings", "--evidence", type=Path, help="Verify the selected check against a new recorded run")
    cli_flags.add(inputs, "findings", "--release-spec", type=Path, help="Rerun only the selected release check using this trusted spec")
    cli_flags.add(inputs, "visibility", "--answer-key", type=Path, help="Rerun only the affected Choice cells using this key")
    cli_flags.add(inputs, "inputs", "--tasks", type=Path, help="Rerun only the affected agent sessions from this task directory or catalog")
    cli_flags.add(parser, "output", "--out-dir", type=Path, help="New directory for live agent retest records and transcripts")
    parser.add_argument("--mode", dest="agent_mode", choices=("host", "docker", "harbor"), help="Agent session mode (default host)")
    cli_flags.add(parser, "coding_agent", "--route", choices=("litellm", "bedrock"), help="Model route for host mode")
    cli_flags.add(parser, "coding_agent", "--endpoint", help="Model API base URL for host mode")
    cli_flags.add(parser, "coding_agent", "--key-env", help="Environment variable holding the host route credential")
    cli_flags.add(parser, "usage_evidence", "--helper", type=_helper, metavar="NAME=DIR",
                  help="Shipping overlay for the finding's recorded helper arm in host mode")
    cli_flags.add(parser, "role_models", "--judge", type=lambda value: _pair(value, "/"),
                  metavar="PROVIDER/MODEL", help="Independent judge used for a live Choice recheck")
    cli_flags.add(parser, "visibility", "--web-route", action="append", type=lambda value: _pair(value, "="),
                  metavar="PROVIDER=URL", help="Full Responses endpoint for the original web-search provider")
    cli_flags.add(parser, "visibility", "--web-key-env", action="append", metavar="PROVIDER=ENV",
                  help="Variable holding this provider's web route credential")
    cli_flags.add(parser, "visibility", "--notes", type=Path, help="Updated source page fixes and content plans")
    cli_flags.add(parser, "findings", "--cwd", type=Path, default=Path("."), help="Working directory for the recorded command")
    cli_flags.add(parser, "findings", "--pass-env", action="append", default=[], metavar="NAME",
                  help="Pass through a required environment variable by name. Repeat for more than one.")
    cli_flags.add(parser, "dry_run", "--dry-run", action="store_true", help="Print the command without executing it")
    cli_flags.add(parser, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=_recheck, emits_cli_output=True, cli_kind="recheck")
