# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Local inspection, diagnosis and paired evaluation for the tools command."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dokimi import cli_flags, cli_output
from dokimi.artifacts import save_artifact
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError, read_json_input


def _collection_spec(args: argparse.Namespace):
    from dokimi.tool_study.experiment import graph_spec
    from dokimi.tool_study.interface_graph import read_graph
    from dokimi.tool_study.study_spec import CollectionSpec

    holdout, controls = tuple(args.holdout_family or ()), tuple(args.control_task or ())
    if args.graph is not None:
        if args.interface or args.competitor or args.operation_alias:
            raise InputError("a graph already declares the interface, aliases and competing operations")
        return graph_spec(read_graph(Path(args.graph)), args.operation, holdout, controls)
    interface = args.interface or ("mcp" if args.operation.startswith("mcp__") else "cli")
    return CollectionSpec(interface, args.operation, tuple(args.operation_alias or ()),
                          tuple(args.competitor or ()), holdout, controls)


def _run_experiment(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.compare import load
    from dokimi.tool_study.experiment import optimize_batch, write_variants

    if args.tools_command == "variants":
        return {"variants": write_variants(Path(args.graph), args.operation, load(args.suite),
                                           Path(args.out_dir), args.patch_path)}
    candidates = [(arm, Path(graph)) for arm, graph in args.candidate_arm]
    return optimize_batch(Path(args.directory), args.arm, _collection_spec(args), candidates,
                          args.success_code or [0], args.trace_converter, args.tie_breaker)


def _compare(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.analysis import study_check
    from dokimi.tool_study.compare import compare, load

    base, candidate = load(args.baseline), load(args.candidate)
    if args.analysis or args.require_cohort or args.margin_pp is not None or args.repeat_baseline or args.require_improvement:
        repeat = load(args.repeat_baseline) if args.repeat_baseline else None
        return study_check(base, candidate, args.require_cohort or [], args.margin_pp, repeat, args.require_improvement)
    return compare(base, candidate)


def _optimize(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.compare import load
    from dokimi.tool_study.repeated import optimize_studies

    repeat = load(args.repeat_baseline) if args.repeat_baseline else None
    return optimize_studies(load(args.baseline), [load(p) for p in args.candidate], args.tie_breaker, repeat)


def _replay(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.interface_graph import read_graph
    from dokimi.tool_study.compare import load
    from dokimi.tool_study.replay import check_callers, replay

    report = replay(read_graph(Path(args.baseline)), read_graph(Path(args.candidate)))
    if args.callers:
        return check_callers(report, load(args.callers[0]), load(args.callers[1]))
    return report


def _run(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.collect import collect, text_input
    from dokimi.tool_study.compare import benchmark, load
    from dokimi.tool_study.rules import diagnose, inspect_help, inspect_mcp

    command = args.tools_command
    if command == "inspect":
        return inspect_help(text_input(Path(args.cli))) if args.cli is not None else inspect_mcp(read_json_input(args.mcp))
    if command == "collect":
        study = collect(Path(args.directory), args.arm, args.operation, args.success_code or [0],
                        args.trace_converter, spec=_collection_spec(args))
        try:
            save_artifact("tool_study", study, Path(args.out))
        except OSError as exc:
            raise InputError(f"{args.out}: {exc}") from exc
        return benchmark(study)
    if command == "compare":
        return _compare(args)
    if command == "optimize":
        return _optimize(args)
    if command == "replay-names":
        return _replay(args)
    if command in ("variants", "optimize-batch"):
        return _run_experiment(args)
    study = load(args.suite)
    if command == "benchmark":
        return benchmark(study)
    if command == "suggest":
        return diagnose(study, suggest=True, purpose=args.purpose, example=args.example)
    return diagnose(study)


def _command(args: argparse.Namespace) -> None:
    if args.tools_command == "routing":
        from dokimi.tool_study.routing import report

        data = report(args.suite, args.baseline)
    elif args.tools_command == "handoffs":
        from dokimi.tool_study.handoffs import read_handoffs

        data = read_handoffs(Path(args.trace))
    else:
        data = _run(args)
    if args.json:
        outputs = {"out": args.out} if args.tools_command == "collect" else None
        verdict = None
        if getattr(args, "check", False):
            verdict = {"regression": "fail", "no_observed_regression": "pass",
                       "inconclusive": "inconclusive"}[data["status"]]
        steps = []
        follow = {"benchmark": "diagnose", "diagnose": "suggest"}.get(args.tools_command)
        if follow:
            argv = ["dokimi", "tools", follow, f"--suite={args.suite}"]
            steps.append(cli_output.free_step(argv, "Review the evidence for changes to this interface."))
        cli_output.emit_leaf(args.cli_kind, data, artifacts=outputs, verdict=verdict, next_steps=steps)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=True))
    if getattr(args, "check", False):
        if data["status"] == "inconclusive":
            raise SystemExit(EXIT_INCONCLUSIVE)
        if data["status"] == "regression":
            raise SystemExit(EXIT_FAILURE)


def _leaf(sub: argparse._SubParsersAction, command: str, description: str) -> argparse.ArgumentParser:
    parser = sub.add_parser(command, help=description, description=description)
    parser.add_argument("--json", action="store_true", help="Print a cli_output.v1 document")
    parser.set_defaults(func=_command, emits_cli_output=True, cli_kind=f"tools {command}")
    return parser


def _collection_flags(collect: argparse.ArgumentParser, *, graph_required: bool = False) -> None:
    from dokimi.tool_study.study_spec import INTERFACES

    collect.add_argument("directory", help="Completed repository batch directory")
    cli_flags.add(collect, "arm", "--arm", required=True, help="Exact recorded arm label (baseline for optimize-batch)")
    collect.add_argument("--operation", required=True, help="Target public name, or stable operation ID with --graph")
    collect.add_argument("--graph", required=graph_required, help="Interface graph JSON")
    if graph_required:
        collect.set_defaults(interface=None, operation_alias=None, competitor=None)
    else:
        collect.add_argument("--interface", choices=INTERFACES, help="Interface used to classify trace events")
        collect.add_argument("--operation-alias", action="append", help="Another public name of the target operation")
        collect.add_argument("--competitor", action="append", help="Known public name of a competing CLI operation")
    collect.add_argument("--holdout-family", action="append", required=graph_required,
                         help="Preassigned held-out task family, repeatable")
    collect.add_argument("--control-task", action="append", help="Preassigned no-tool control task, repeatable")
    collect.add_argument("--trace-converter", choices=("claude-stream-json", "codex-json", "copilot-json"),
                         help="Trace converter used by a custom harness profile")
    collect.add_argument("--success-code", type=int, action="append", help="Successful exit code, repeatable (default 0)")


def _optimization_flags(parser: argparse.ArgumentParser) -> None:
    from dokimi.tool_study.compare import RESOURCES

    parser.add_argument("--tie-breaker", choices=RESOURCES, default="tokens",
                        help="Minimize this resource per success after maximizing verified solves")
    parser.add_argument("--check", action="store_true",
                        help="Exit 1 on holdout regression, 3 without an observed holdout improvement")


def register(sub: argparse._SubParsersAction) -> None:
    inspect = _leaf(sub, "inspect", "Inspect saved CLI help or an MCP tools/list result without executing the tool")
    source = inspect.add_mutually_exclusive_group(required=True)
    source.add_argument("--cli", help="UTF-8 file containing the captured help text")
    source.add_argument("--mcp", help="JSON file containing the tools/list result")
    collect = _leaf(sub, "collect", "Extract a graded interface study from one repo run arm")
    _collection_flags(collect)
    cli_flags.add(collect, "output", "--out", required=True, help="Write tool_study.v1 here")
    variants = _leaf(sub, "variants", "Draft interface variants and optional repo run patches from training evidence")
    cli_flags.add(variants, "suite", "--suite", required=True, help="Graded baseline study JSON file")
    variants.add_argument("--graph", required=True, help="Baseline interface graph JSON")
    variants.add_argument("--operation", required=True, help="Stable target operation ID")
    cli_flags.add(variants, "output", "--out-dir", required=True, help="Write variant graphs and patches here")
    variants.add_argument("--patch-path", help="Repository-relative path of the graph loaded by the interface")
    handoffs = _leaf(sub, "handoffs", "Join Claude Code agent requests with task completion evidence")
    handoffs.add_argument("--trace", required=True, help="Claude Code stream JSONL file for one session")
    routing = _leaf(sub, "routing", "Score choices, dispatches, verified outcomes and format independently")
    cli_flags.add(routing, "suite", "--suite", required=True, help="Recorded routing_study.v1 JSON file")
    cli_flags.add(routing, "baseline", "--baseline", help="Optional routing_study.v1 for a paired comparison")
    replay = _leaf(sub, "replay-names", "Check old public names and aliases against the new operation IDs")
    cli_flags.add(replay, "baseline", "--baseline", required=True, help="Original interface graph JSON")
    replay.add_argument("--candidate", required=True, help="New interface graph JSON")
    replay.add_argument("--callers", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="Two graded runs of the same legacy callers")
    replay.add_argument("--check", action="store_true", help="Exit 1 on missing or redirected names")
    batch = _leaf(sub, "optimize-batch", "Collect measured repo run arms and check the selected interface variant")
    _collection_flags(batch, graph_required=True)
    batch.add_argument("--candidate-arm", action="append", nargs=2, metavar=("ARM", "GRAPH"), required=True,
                       help="Exact recorded arm label and its interface graph JSON path, repeatable")
    _optimization_flags(batch)
    for name, description in [
        ("benchmark", "Score recorded trials by model including input per success"),
        ("diagnose", "Locate tool use problems in recorded trials"),
        ("suggest", "Propose changes and controls from training trials only"),
    ]:
        parser = _leaf(sub, name, description)
        cli_flags.add(parser, "suite", "--suite", required=True, help="Graded tool_study.v1 JSON file")
        if name == "suggest":
            parser.add_argument("--purpose", help="Verified purpose of the operation for draft descriptions")
            parser.add_argument("--example", help="Verified invocation to include in a draft")
    for name, description in [
        ("compare", "Pair two graded studies by task, model and repetition"),
        ("optimize", "Select on training tasks and evaluate the winner on held-out cases"),
    ]:
        parser = _leaf(sub, name, description)
        cli_flags.add(parser, "baseline", "--baseline", required=True, help="Baseline tool_study.v1 JSON file")
        if name == "compare":
            parser.add_argument("--candidate", required=True, help="Candidate tool_study.v1 JSON file")
            parser.add_argument("--repeat-baseline", help="Unchanged baseline rerun with a distinct variant name")
            parser.add_argument("--require-improvement", action="store_true",
                                help="Require the same supported improvement against every baseline")
            parser.add_argument("--analysis", action="store_true", help="Show cohort costs and paired family intervals")
            parser.add_argument("--require-cohort", action="append", help="Require this task class in both studies, repeatable")
            parser.add_argument("--margin-pp", type=float, help="Acceptable quality loss in percentage points for efficiency analysis")
            parser.add_argument("--check", action="store_true", help="Exit 1 on loss, required action violation or new control call, 3 on incomplete evidence")
        else:
            _optimization_flags(parser)
            parser.add_argument("--repeat-baseline", help="Screen candidates against an unchanged rerun")
            parser.add_argument("--candidate", required=True, action="append", help="Candidate tool_study.v1 JSON file, repeat for each variant")
