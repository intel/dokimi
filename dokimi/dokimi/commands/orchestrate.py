# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""evaluate subcommand: the one-command full pipeline (orchestrator)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi.commands.lost_calls import exit_if_calls_lost, pipeline_calls
from dokimi import cli_flags
from dokimi.eval.judge_sampling import check_judge_sampling
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.llm import CALLER_CHOICES
from dokimi.llm_cli import SamplingError
from dokimi.model_names import check_bedrock_model
from dokimi.model_names import warn_judge_independence as _warn_judge_independence
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_JUDGE_PROVIDER,
    JUDGE_MODEL_FOR_PROVIDER,
    JUDGE_MODEL_HELP,
    TOP_K_HELP,
)
from dokimi.files import InputError


def cmd_evaluate(args: argparse.Namespace) -> None:
    """Run full evaluation pipeline (orchestrator)."""
    from dokimi.commands import pipeline_run
    from dokimi.commands._shared import resolve_top_k
    from dokimi.mcp.factory import require_known_doc_source_format, require_local_doc_source
    from dokimi.orchestrator import EvaluationPipeline, EvaluationSettings
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    if not getattr(args, "repo", None) and not getattr(args, "description", None):
        raise InputError("either --repo or --description must be provided.")
    if not (args.product or "").strip():  # the plan's suite id: refused here, before a run directory opens
        raise InputError("--product must not be empty.")
    model = getattr(args, "judge_model", None)
    check_bedrock_model(args.judge_provider, model or "")
    try:  # before any persona, question or answer is paid for; the judge would refuse later
        check_judge_sampling(args.judge_provider, model,
                             getattr(args, "judge_temperature", None), None)
    except SamplingError as exc:  # the same exit as the other judge commands' sampling refusal
        raise InputError(str(exc)) from exc

    print(f"Starting full evaluation pipeline for {args.product}")
    if args.repo:
        print(f"Repository: {args.repo}")
    else:
        print(f"Description: {(args.description or '')[:80]}")
    print(f"Output directory: {args.output_dir}")
    if args.custom_questions:
        print(f"Custom questions: {args.custom_questions}")
    print()

    _warn_judge_independence(
        answer_provider=args.provider,
        answer_model=args.model,
        judge_provider=args.judge_provider,
        judge_model=args.judge_model,
        context="evaluate",
    )

    top_k = resolve_top_k(args.top_k)  # the flag, else the config, else the default (#1969)
    # #1368, #2095: before the pipeline creates the output directories, one of which may be the source path
    require_known_doc_source_format(getattr(args, "doc_source", "context7"))
    require_local_doc_source(getattr(args, "doc_source", "context7"))
    pipeline_run.refuse_out_dir_in_a_run(args.output_dir, getattr(args, "run_name", None))
    cell = pipeline_run.PipelineCell()  # the pipeline takes its checkpoint; the run directory opens below
    # Create pipeline; it checks --questions and creates the output directories
    try:
        pipeline = EvaluationPipeline(settings=EvaluationSettings(
            product=args.product,
            repo=getattr(args, "repo", None),
            description=getattr(args, "description", None),
            output_dir=Path(args.output_dir),
            custom_questions_path=Path(args.custom_questions) if args.custom_questions else None,
            questions_root=Path(args.questions_root) if getattr(args, "questions_root", None) else None,
            model=args.model,
            provider=args.provider,
            judge_model=args.judge_model,
            judge_provider=args.judge_provider,
            judge_temperature=args.judge_temperature,
            judge_placeholder=getattr(args, "judge_placeholder", False),
            personas_count=args.personas_count,
            questions_per_topic=args.questions_per_topic,
            top_k=top_k,
            rerank_threshold=args.rerank_threshold,
            debug_retrieval=args.debug_retrieval,
            doc_source=getattr(args, "doc_source", "context7"),
            context7_id=getattr(args, "context7_id", None),
            checkpoint=cell.checkpoint,  # the answered questions, until the answers file is saved (#1004)
        ))
    except OSError as exc:  # a missing --questions file, an unusable --out-dir
        raise InputError(str(exc)) from exc

    # the file the run answers: the output directory's cached set, --questions, or the golden set of
    # --questions-root the pipeline found
    golden = getattr(pipeline, "golden_pinned", False)  # a stand-in pipeline (tests) may not have it
    questions = (pipeline_run.cached_set(args.output_dir, args.product, force=False)
                 or (getattr(pipeline, "custom_questions_path", None) if args.custom_questions or golden else None))
    target = pipeline_run.Target(args.product, getattr(args, "doc_source", "context7"),
                                 str(questions) if questions else None, questions,
                                 library_id=getattr(args, "context7_id", None))
    with open_run(runs_root().path, name=getattr(args, "run_name", None)) as run:
        print(f"Run directory: {run.path}")
        model = f"{args.provider}/{args.model}"  # as the judge: one model on two providers is two cells
        run.write_plan(pipeline_run.plan([target], model=model, judge=f"{args.judge_provider}/{args.judge_model}"))
        cell.dest = run.path
        _run_pipeline(pipeline, pipeline_run.PipelineRun(run, model=model), cell, args.product)


def _run_pipeline(pipeline, cells, cell, product: str) -> None:
    """Run the pipeline as the run's one cell and print where its files went; a failure exits 1."""
    try:
        with cells.measure(cell, product):
            cell.watch(pipeline)
            results = pipeline.run()
            cell.returned(results)

        calls = pipeline_calls(pipeline)
        print("\n" + "="*80)
        print("⚠ Pipeline finished, with model calls lost" if calls.lost else
              "✅ Pipeline completed successfully!")
        print("="*80)
        print("\nOutput files:")
        if not results['steps']['personas'].get('skipped', False):
            print(f"  Personas:   {results['steps']['personas']['path']}")
        print(f"  Questions:  {results['steps']['questions_merged']['path']}")
        print(f"  Answers:    {results['steps']['answers']['path']}")
        print(f"  Evaluation: {results['steps']['evaluation']['path']}")
        print(f"  Report:     {results['steps']['report']['path']}")
        print(f"  Run:        {cell.dest} (copies, with run.json)")

        if "summary" in results["steps"]["evaluation"]:
            summary = results["steps"]["evaluation"]["summary"]
            print("\nResults:")
            print(f"  Context avg:      {summary['with_avg']}")
            print(f"  Baseline avg:     {summary['without_avg']}")
            print("  Delta:            " + ("— (a paired difference leaves the float range)"
                                             if summary["delta_avg"] is None else f"{summary['delta_avg']:+.1f}"))

        print(f"\n📊 View full report: cat {results['steps']['report']['path']}")
        exit_if_calls_lost(calls, results["steps"]["report"]["path"])

    except InputError:  # a refused input (a missing --doc-source path, #1368) exits 2 through the CLI
        raise
    except Exception as e:  # noqa: BLE001 - top-level: prints the traceback and exits 1
        print(f"\n❌ Pipeline failed: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(EXIT_FAILURE)


def register(sub, positive_int) -> None:
    """Add the `evaluate` subparser (one-command pipeline)."""
    eval_p = sub.add_parser("evaluate", help="Run full evaluation pipeline (one command)")
    eval_p.add_argument("--product", required=True, help="Product name (e.g., oneDNN)")
    eval_p.add_argument("--repo", default=None, help="GitHub repo (e.g., oneapi-src/oneDNN). Optional if --description is given.")
    eval_p.add_argument("--description", default=None, help="Plain-text product description (used when --repo is not available).")
    cli_flags.add(eval_p, "output", "--out-dir", dest="output_dir", default=".", help="Base output directory")
    cli_flags.add(eval_p, "run_name", "--name", default=None, dest="run_name", metavar="NAME",
                  help="Name the run directory <runs root>/NAME instead of the run id (docs/run-directories.md)")
    cli_flags.add(eval_p, "inputs", "--questions", dest="custom_questions", default=None,
                  metavar="FILE", help="Optional: path to manual questions JSON")
    eval_p.add_argument("--questions-root", default=None, dest="questions_root",
                        help="Directory where the golden question set <product>_golden.json "
                             "is looked up, for example a checkout of the evaluation-content "
                             "repository: --questions-root /path/to/content-repo/questions")
    add_model_flag(
        eval_p, "--model", dest="model", provider_dest="provider",
        providers=CALLER_CHOICES, default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
        help="LLM model for generation/answering",
    )
    add_model_flag(
        eval_p, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    eval_p.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                        help="Judge sampling temperature, recorded as judge_temperature in the eval output")
    eval_p.add_argument("--judge-placeholder", action="store_true", dest="judge_placeholder",
                        help="No effect, warned: a question with no document found is answered with the plain "
                             "prompt and judged (eval score keeps the flag for older answers files)")
    eval_p.add_argument("--personas-count", type=positive_int, default=5, help="Target number of personas")
    eval_p.add_argument("--questions-per-topic", type=positive_int, default=2, help="Questions per topic per persona")
    eval_p.add_argument("--top-k", type=positive_int, default=None, help=TOP_K_HELP)
    eval_p.add_argument("--rerank-threshold", type=float, default=0.3, help="Min relevance score")
    eval_p.add_argument("--debug-retrieval", action="store_true", help="Include retrieval metadata")
    eval_p.add_argument("--doc-source", default="context7",
                        help="Documentation source: 'context7' (default), 'local:<path>', 'url:<url>'")
    eval_p.add_argument("--context7-id", default=None, dest="context7_id",
                        help="Explicit Context7 library ID (e.g., 'intel/mkl-dnn'). Overrides auto-resolution.")
    eval_p.set_defaults(func=cmd_evaluate)
