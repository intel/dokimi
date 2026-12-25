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


def _compare(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.analysis import study_check
    from dokimi.tool_study.compare import compare, load

    base, candidate = load(args.baseline), load(args.candidate)
    if args.analysis or args.require_cohort or args.margin_pp is not None or args.repeat_baseline or args.require_improvement:
        repeat = load(args.repeat_baseline) if args.repeat_baseline else None
        return study_check(base, candidate, args.require_cohort or [], args.margin_pp, repeat, args.require_improvement)
    return compare(base, candidate)


def _run(args: argparse.Namespace) -> dict:
    from dokimi.tool_study.collect import collect, text_input
    from dokimi.tool_study.compare import benchmark, load, optimize
    from dokimi.tool_study.rules import diagnose, inspect_help, inspect_mcp

    command = args.tools_command
    if command == "inspect":
        return inspect_help(text_input(Path(args.cli))) if args.cli is not None else inspect_mcp(read_json_input(args.mcp))
    if command == "collect":
        study = collect(Path(args.directory), args.arm, args.operation, args.success_code or [0], args.trace_converter)
        try:
            save_artifact("tool_study", study, Path(args.out))
        except OSError as exc:
            raise InputError(f"{args.out}: {exc}") from exc
        return benchmark(study)
    if command == "compare":
        return _compare(args)
    if command == "optimize":
        return optimize(load(args.baseline), [load(p) for p in args.candidate], args.tie_breaker)
    study = load(args.suite)
    if command == "benchmark":
        return benchmark(study)
    if command == "suggest":
        return diagnose(study, suggest=True, purpose=args.purpose, example=args.example)
    return diagnose(study)


def _command(args: argparse.Namespace) -> None:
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


def register(sub: argparse._SubParsersAction) -> None:
    from dokimi.tool_study.compare import RESOURCES

    inspect = _leaf(sub, "inspect", "Inspect saved CLI help or an MCP tools/list result without executing the tool")
    source = inspect.add_mutually_exclusive_group(required=True)
    source.add_argument("--cli", help="UTF-8 file containing the captured help text")
    source.add_argument("--mcp", help="JSON file containing the tools/list result")
    collect = _leaf(sub, "collect", "Extract a graded interface study from one repo run arm")
    collect.add_argument("directory", help="Completed repository batch directory")
    cli_flags.add(collect, "arm", "--arm", required=True, help="Exact recorded arm label")
    collect.add_argument("--operation", required=True, help="CLI route or full mcp__server__tool name")
    collect.add_argument("--trace-converter", choices=("claude-stream-json", "codex-json", "copilot-json"),
                         help="Trace converter used by a custom harness profile")
    collect.add_argument("--success-code", type=int, action="append", help="Successful exit code, repeatable (default 0)")
    cli_flags.add(collect, "output", "--out", required=True, help="Write tool_study.v1 here")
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
            parser.add_argument("--tie-breaker", choices=RESOURCES, default="tokens",
                                help="Minimize this resource per success after maximizing verified solves")
            parser.add_argument("--check", action="store_true",
                                help="Exit 1 on holdout regression, 3 without an observed holdout improvement")
            parser.add_argument("--candidate", required=True, action="append", help="Candidate tool_study.v1 JSON file, repeat for each variant")
