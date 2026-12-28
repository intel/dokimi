# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""report subcommand group: eval, generate, model-compare, summary."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from pathlib import Path
from dokimi import cli_flags
from dokimi.artifacts import checked_if_stamped
from dokimi.commands._output import exit_on_rejected
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.files import InputError, read_json_input


@contextlib.contextmanager
def _human_stdout(args: argparse.Namespace):
    """Under ``--json`` the leaf's human lines go to stderr, so stdout holds only its cli_output.v1 document (#94 F2)."""
    if not getattr(args, "json", False):
        yield
        return
    from dokimi import cli_output

    with cli_output.quiet_stdout():
        yield


def _emit(args: argparse.Namespace, kind: str, data, **fields) -> None:
    """The ``--json`` document of a report leaf: its payload under ``data``; call it after the leaf's writes."""
    from dokimi import cli_output

    if getattr(args, "json", False):
        cli_output.emit_leaf(kind, data, **fields)


def _write_combined_report(args, regular_runs, golden_runs, run_ids, warnings) -> None:
    """Write the combined model-compare report, exiting cleanly if the output is unwritable."""
    from dokimi.report.model_compare import generate_combined_report

    try:
        generate_combined_report(
            regular_runs,
            golden_runs,
            run_ids,
            args.out,
            treatment_arm=getattr(args, "treatment_arm", None),
            correction=getattr(args, "stats_correction", "holm"),
            pool_replicates=getattr(args, "pool_replicates", False),
            warnings=warnings,
        )
    except OSError as exc:
        print(f"Error: cannot write {args.out}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None


def cmd_report_model_compare(args: argparse.Namespace) -> None:
    """Compare multiple model runs and write a Markdown report."""
    from dokimi.report.model_compare import (
        check_run_consistency,
        load_run,
    )

    run_ids = [rid.strip() for rid in args.run_ids.split(",")]
    if not run_ids or any(not rid for rid in run_ids) or len(set(run_ids)) != len(run_ids):
        raise InputError("--run-ids must contain unique, non-empty labels")

    if not args.regular_runs and not args.golden_runs:
        raise InputError("must provide at least --regular-runs or --golden-runs")

    for flag, paths in (("--regular-runs", args.regular_runs), ("--golden-runs", args.golden_runs)):
        if paths and len(paths) != len(run_ids):
            raise InputError(f"number of {flag} paths ({len(paths)}) must match "
                             f"number of run IDs ({len(run_ids)})")

    regular_runs = []
    if args.regular_runs:
        for run_id, path in zip(run_ids, args.regular_runs, strict=True):
            with _human_stdout(args):
                print(f"Loading {run_id} (regular): {path}")
            regular_runs.append((run_id, checked_if_stamped("arms", load_run(path), path, flag="--regular-runs")))

    golden_runs = []
    if args.golden_runs:
        for run_id, path in zip(run_ids, args.golden_runs, strict=True):
            with _human_stdout(args):
                print(f"Loading {run_id} (golden): {path}")
            golden_runs.append((run_id, checked_if_stamped("arms", load_run(path), path, flag="--golden-runs")))

    # Consistency checks — hard errors abort, warnings go to stderr *and* into
    # the report body so a shared .md still carries them
    pinned_arm = getattr(args, "treatment_arm", None)
    pool_replicates = getattr(args, "pool_replicates", False)
    all_warnings: list[str] = []
    if regular_runs:
        all_warnings += check_run_consistency(
            regular_runs, "regular", pinned_arm, pool_replicates=pool_replicates
        )
    if golden_runs:
        all_warnings += check_run_consistency(
            golden_runs, "golden", pinned_arm, pool_replicates=pool_replicates
        )
    for w in all_warnings:
        print(w, file=sys.stderr)

    with _human_stdout(args):
        _write_combined_report(args, regular_runs, golden_runs, run_ids, all_warnings)
    _emit(args, "report model-compare", {"out": args.out, "run_ids": run_ids, "warnings": all_warnings},
          artifacts={"out": args.out})


def _generate_eval_report(eval_path: str, out_path: str, answers_path: str | None = None) -> None:
    """``generate_report``, or the one-condition page of a knowledge run; exit 1 when the schema refuses the Q&A
    sidecar (the markdown is written by then). ``answers_path``: the run's answers for the sidecar."""
    from dokimi.report.single_condition_report import write_eval_report

    with exit_on_rejected("report_qa"):
        write_eval_report(eval_path=eval_path, out_path=out_path, answers_path=answers_path)


def cmd_report_eval(args: argparse.Namespace) -> None:
    """Generate quality report from eval JSON (dynamic vs static breakdown)."""
    from dokimi.records import RecordError
    from dokimi.runs.resolve import resolve_with

    # A run keeps its answers beside its eval, not in the answers/ the sidecar looks in for a file.
    args.eval, answers = resolve_with(args.eval, "eval", flag="--eval", beside="answers")

    if args.out:
        out = args.out
    elif getattr(args, "run_id", None):
        out = f"results/{args.product.lower()}_{args.run_id}/reports/{args.product}_full.md"
    else:
        out = f"results/{args.product}/reports/{args.product}_full.md"
    try:
        with _human_stdout(args):
            _generate_eval_report(args.eval, out, answers)
    except RecordError as exc:
        raise InputError(str(exc)) from exc
    except OSError as exc:
        print(f"Error: cannot write {out}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None
    qa_json = os.path.splitext(out)[0] + ".qa.json"  # the sidecar the page writes beside it
    _emit(args, "report eval", {"out": out, "qa_json": qa_json}, artifacts={"out": out, "qa_json": qa_json})


def cmd_report_generate(args: argparse.Namespace) -> None:
    """Generate comprehensive analysis report from eval results."""
    from dokimi.records import RecordError
    from dokimi.report import ReportGenerator

    # Load eval and questions
    eval_data = read_json_input(args.eval, flag="--eval")
    # Every --format: a report of no evaluations has nothing to show, and an empty
    # eval means the run that wrote it judged nothing: a failed run, exit 1.
    evaluations = eval_data.get("evaluations", []) if isinstance(eval_data, dict) else eval_data
    if isinstance(evaluations, list) and not evaluations:  # {}, {"evaluations": []}, []
        print(f"Error: --eval {args.eval} holds no evaluations", file=sys.stderr)
        raise SystemExit(EXIT_FAILURE)
    if not isinstance(eval_data, dict):
        raise InputError(f"{args.eval} must hold a JSON object")
    from dokimi.questions.artifact import load_questions

    try:
        questions_data = load_questions(args.questions).artifact
    except OSError as exc:
        raise InputError(f"cannot read {args.questions}: {exc}") from exc
    except ValueError as exc:  # ArtifactValidationError: names the record and the fix
        raise InputError(f"{exc} (the --questions file)") from exc

    # Generate report
    generator = ReportGenerator()
    try:
        report = generator.generate_report(
            eval_data=eval_data,
            questions_data=questions_data,
            output_format=args.format
        )
    except RecordError as exc:
        raise InputError(f"{args.eval} {exc}") from exc

    with _human_stdout(args):
        print(f"Loaded {len(eval_data.get('evaluations', []))} evaluations from {args.eval}")
        print(f"Loaded {len(questions_data.get('questions', []))} questions from {args.questions}")

    # Save output
    output_path = Path(args.output) if args.output else Path(f"reports/{args.product}.{args.format}")
    from dokimi.commands._output import write_report_text

    try:
        write_report_text(output_path, report)
    except OSError as exc:
        print(f"Error: cannot write {output_path}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None

    _emit(args, "report generate", {"out": str(output_path), "format": args.format,
                                    "evaluations": len(eval_data.get("evaluations", [])),
                                    "questions": len(questions_data.get("questions", []))},
          artifacts={"out": str(output_path)})
    with _human_stdout(args):
        print(f"\n✅ Generated report: {output_path}")

    # Print summary to console
    if args.format == "markdown":
        with _human_stdout(args):
            print("\n" + "="*80)
            print(report.split("---")[0])  # Print just the summary section


def _refuse_absent_inputs(paths: list[str]) -> None:
    """Exit 2 before anything is summarised: a path the user named that does not exist, or inputs holding no
    document at all. An existing directory with no ``*.json`` beside other inputs stays a ``not_run`` row."""
    from dokimi.report.summary import expand_inputs

    if "" in paths:
        raise InputError("input path is empty")
    missing = []
    for raw in paths:
        try:
            Path(raw).stat()
        except (FileNotFoundError, NotADirectoryError):
            missing.append(raw)
        except (OSError, ValueError) as exc:
            reason = (exc.strerror or str(exc)) if isinstance(exc, OSError) else str(exc)
            raise InputError(f"cannot access {raw!r}: {reason}") from exc
    if missing:
        raise InputError(f"no such file or directory: {', '.join(missing)}")
    try:
        expanded = expand_inputs(paths)
    except OSError as exc:  # a directory that cannot be listed would read as one with no *.json file
        raise InputError(f"cannot list {exc.filename or 'an input directory'}: {exc.strerror or exc}") from exc
    if all(p.is_dir() for p in expanded):  # a file, a pipe or a FIFO is read, whatever it holds
        raise InputError(f"no *.json file to summarize in {', '.join(paths)}")


def cmd_report_summary(args: argparse.Namespace) -> None:
    """Merge cli_output.v1 documents into one summary. Exit 2 on an absent input (a gate must not pass on a typo);
    exit 0 once written, the gate staying each leaf's own exit code."""
    from dokimi.report.summary import render, summarize

    _refuse_absent_inputs(args.inputs)
    from dokimi.commands._output import write_text_or_exit

    summary = summarize(args.inputs)
    if getattr(args, "json", False):  # the merged summary under data; --out still writes its text
        if args.out:
            write_text_or_exit(Path(args.out), render(summary, args.format))
        _emit(args, "report summary", summary, artifacts={"out": args.out} if args.out else None)
        return
    text = render(summary, args.format)
    if args.out:
        write_text_or_exit(Path(args.out), text)
    else:
        sys.stdout.write(text)


def register(sub, positive_int) -> None:
    """Add the `report` subcommand group."""
    report_p = sub.add_parser("report", help="Generate analysis reports")
    report_sub = report_p.add_subparsers(dest="report_cmd", required=True)

    # report eval — lightweight, no questions needed
    eval_r_p = report_sub.add_parser("eval", help="Generate quality report from eval JSON (dynamic vs static breakdown)")
    eval_r_p.add_argument("--product", required=True, help="Product name (e.g., oneDAL)")
    eval_r_p.add_argument("--eval", required=True,
                          help="Eval JSON file, or a run (its directory, run_id or name) whose eval to read")
    cli_flags.add(eval_r_p, "run_name", "--name", default=None, dest="run_id", metavar="NAME",
                  help="Run name (e.g. gpt4o). Auto-sets output path.")
    eval_r_p.add_argument("--out", default=None, help="Output .md file (default: results/{product}/reports/{product}_full.md)")
    cli_flags.add(eval_r_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the written report and its Q&A sidecar under data)")
    eval_r_p.set_defaults(func=cmd_report_eval, emits_cli_output=True, cli_kind="report eval")

    # report generate
    gen_r_p = report_sub.add_parser("generate", help="Generate comprehensive report from eval results")
    gen_r_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    gen_r_p.add_argument("--eval", required=True, help="Path to eval JSON file")
    gen_r_p.add_argument("--questions", required=True, help="Path to questions JSON file")
    cli_flags.add(gen_r_p, "output", "--out", dest="output", default=None, help="Output file (default: reports/{product}.md)")
    gen_r_p.add_argument("--format", default="markdown", choices=["markdown", "json"], help="Output format")
    cli_flags.add(gen_r_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the output file and the counts under data)")
    gen_r_p.set_defaults(func=cmd_report_generate, emits_cli_output=True, cli_kind="report generate")

    # report model-compare
    mc_p = report_sub.add_parser(
        "model-compare",
        help="Compare multiple model runs over a common question set and write a Markdown report",
    )
    mc_p.add_argument(
        "--regular-runs",
        nargs="+",
        dest="regular_runs",
        help="Paths to regular-question arms JSON files (one per model, same order as --run-ids)",
    )
    mc_p.add_argument(
        "--golden-runs",
        nargs="+",
        dest="golden_runs",
        help="Paths to golden-question arms JSON files (one per model, same order as --run-ids)",
    )
    mc_p.add_argument(
        "--run-ids",
        required=True,
        dest="run_ids",
        help="Comma-separated run labels (e.g. sonnet46,opus48)",
    )
    mc_p.add_argument("--out", required=True, help="Output Markdown file path")
    mc_p.add_argument(
        "--treatment-arm",
        default=None,
        dest="treatment_arm",
        help=(
            "Name of the treatment arm to use as the scored context arm. "
            "Required when a run contains more than one non-baseline arm."
        ),
    )
    cli_flags.add(
        mc_p, "policy", "--correction",
        default="holm",
        dest="stats_correction",
        # Literal so registering the CLI stays stdlib-only; eval.stats.CORRECTIONS
        # is the source of truth and a test guards against drift.
        choices=["holm", "bh"],
        help=(
            "Multiple-comparison correction applied across the compared runs: "
            "holm (family-wise error, default) or bh (false discovery rate)."
        ),
    )
    mc_p.add_argument(
        "--pool-replicates",
        action="store_true",
        dest="pool_replicates",
        help=(
            "Average runs that share a configuration (same answer model/provider, "
            "judge, sampling, harness, plugin set and arms) into one row per "
            "configuration, instead of treating them "
            "as rival models. Required when any configuration appears more than once."
        ),
    )
    cli_flags.add(mc_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the written report and its warnings under data)")
    mc_p.set_defaults(func=cmd_report_model_compare, emits_cli_output=True, cli_kind="report model-compare")

    # report summary
    sm_p = report_sub.add_parser(
        "summary",
        help="Merge cli_output.v1 documents (files or directories of *.json) into one summary",
    )
    sm_p.add_argument("inputs", nargs="+", metavar="PATH",
                      help="cli_output.v1 files, or directories whose *.json files are read")
    sm_p.add_argument("--format", default="markdown", choices=["markdown", "json", "annotations", "sarif"],
                      help="markdown (job summary, PR comment, terminal), json, annotations (::error/::warning "
                           "lines), or sarif (SARIF 2.1.0 for code scanning in GitHub, Azure DevOps, GitLab, Jenkins)")
    sm_p.add_argument("--out", default=None, help="Write to this file instead of stdout")
    cli_flags.add(sm_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the merged summary under data)")
    sm_p.set_defaults(func=cmd_report_summary, emits_cli_output=True, cli_kind="report summary")

    from dokimi.commands import opportunities

    opportunities.register(report_sub, positive_int)  # report opportunities
