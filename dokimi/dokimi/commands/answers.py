# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""answers subcommand group: generate."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi import cli_flags
from dokimi.llm import CALLER_CHOICES
from dokimi.commands._shared import load_runtime_config, require_ragas, run_ragas_eval
from dokimi.eval.arms_refusals import refuse_knowledge_provider
from dokimi.records import BASELINE, CONTEXT, question_id, records
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_CONCURRENCY,
    DEFAULT_JUDGE_MODEL,
    DEFAULT_JUDGE_PROVIDER,
    DEFAULT_MAX_TOKENS_PER_QUESTION,
    DEFAULT_RETRIEVAL_TOP_K,
)
from dokimi.files import InputError
from dokimi.write_probe import can_write


def _load_questions(path: str) -> list:
    from dokimi.questions.artifact import load_questions

    try:
        questions = load_questions(path).questions
    except ValueError as exc:  # ArtifactValidationError: names the record and the fix
        raise InputError(str(exc)) from exc
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc.strerror or exc}") from exc
    for i, q in enumerate(questions):
        _refuse_two_texts(q, path, i)
    return questions


def _refuse_two_texts(q: dict, path: str, index: int) -> None:
    """A row whose ``question`` and ``question_text`` differ: the arms runner answers ``question_text``, the
    question set's ``question`` may be the revised text, and nothing says which one the row means."""
    question, text = q.get("question"), q.get("question_text")
    if not (isinstance(question, str) and isinstance(text, str) and question.strip() and text.strip()):
        return
    if question.strip() != text.strip():
        qid = question_id(q)
        where = f"question {qid!r}" if qid is not None else f"question #{index}"
        raise InputError(f"{path}: {where} has a question {question!r} and a different question_text "
                         f"{text!r}; keep the one to answer")


def _output_path(args: argparse.Namespace) -> Path:
    if args.output:
        return Path(args.output)
    if getattr(args, "run_id", None):
        return Path(f"results/{args.product.lower()}_{args.run_id}/answers/{args.product}.json")
    return Path(f"answers/{args.product}.json")


def cmd_answers_generate(args: argparse.Namespace) -> None:
    """Generate context-arm and baseline answers for questions, through ``ArmRunner`` (#228 step 6)."""
    if getattr(args, "ragas", False):
        require_ragas()
    from dokimi.commands._output import check_artifact_output
    from dokimi.commands.arms import pipeline_checkpoint
    from dokimi.orchestrator.arm_answering import PipelineArms

    config = load_runtime_config()
    _retrieval_cfg = config.get("retrieval") or {}
    if args.top_k is None:
        args.top_k = _retrieval_cfg.get("top_k", DEFAULT_RETRIEVAL_TOP_K)
        if isinstance(args.top_k, bool) or not isinstance(args.top_k, int) or args.top_k < 1:
            raise InputError(f"retrieval.top_k in the config must be a positive integer, "
                             f"got {args.top_k!r}")

    questions = _load_questions(args.questions)
    if not questions:  # as evaluate refuses one: the arms adapter cannot write an answers file of no records
        raise InputError(f"No questions to answer: {args.questions} has no questions")
    print(f"Loaded {len(questions)} questions from {args.questions}")

    mcp_client, library_id = _doc_source(args)
    output_path = _output_path(args)
    # The answers file is saved only at the end, so a bad --out or checkpoint name is refused before any answer is
    # paid for (as evaluate's _open_checkpoint); after the doc source, whose refusal must not leave --out's dirs.
    check_artifact_output(str(output_path))
    checkpoint = pipeline_checkpoint(output_path)  # the answered questions, until the answers file is saved (#1004)
    if not can_write(output_path.parent, child=checkpoint.name().name):  # an answers file written in place passes above
        raise InputError(f"cannot write {output_path}: {output_path.parent} takes no new file for the checkpoint")
    print(f"Generating answers for {args.product} (library_id={library_id})")
    print(f"Using model: {args.provider}/{args.model}")

    # The baseline arm, and the docs arm unless --doc-source none: evaluate's answering, as an answers.v1 file.
    arms = PipelineArms(mcp_client, library_id, product=args.product, model=args.model, provider=args.provider,
                        top_k=args.top_k, rerank_threshold=args.rerank_threshold, retrieval_tokens=args.max_tokens)
    try:
        output = arms.save_answers(questions, args.concurrency, output_path, checkpoint=checkpoint,
                                   debug_retrieval=args.debug_retrieval)
    except OSError as exc:
        if checkpoint.failed:  # its error names the checkpoint file
            raise InputError(str(exc)) from exc
        raise InputError(f"cannot write {output_path}: {exc.strerror or exc}") from exc
    answers = output["answers"]
    _print_summary(answers, len(questions), docs_arm=mcp_client is not None)
    print(f"\n✅ Saved answers to {output_path}")
    if arms.stop_error is not None:  # the file is complete for what was asked, not for the run
        print(f"Error generating answers: stopped after {len(answers)} of {len(questions)} questions: "
              f"{arms.stop_error}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)

    # Optional RAGAS meta-evaluation (--ragas flag)
    if getattr(args, "ragas", False):
        run_ragas_eval(answers, output_path, args)


def _doc_source(args: argparse.Namespace) -> tuple:
    """``(doc-source client, library id)``; no client for ``--doc-source none``, a baseline-only run."""
    from dokimi.mcp.factory import (
        create_doc_source_client,
        require_local_doc_source,
        resolve_library_id_for_product,
    )

    doc_source = getattr(args, "doc_source", "context7")
    print(f"Documentation source: {doc_source}")
    context7_id = getattr(args, "context7_id", None)
    if doc_source == "none":
        # Baseline only: imported evals (`eval import`) are asked without doc context.
        refuse_knowledge_provider(args.provider)
        return None, args.product
    require_local_doc_source(doc_source)
    mcp_client = create_doc_source_client(doc_source)
    if context7_id:
        print(f"Using explicit Context7 library ID: {context7_id}")
    try:
        return mcp_client, resolve_library_id_for_product(args.product, mcp_client, explicit_id=context7_id)
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def _print_summary(answers: list, requested: int, *, docs_arm: bool) -> None:
    """How many questions each arm answered, and how many records name an error."""
    recs = records(answers, source="the answers file", kind="answers")
    if len(recs) < requested:
        print(f"  Stopped: {requested - len(recs)} of {requested} questions not asked (run-wide error)")
    print("\n✓ Generated answers:")
    if docs_arm:  # a knowledge run (--doc-source none) has no context arm to count
        print(f"  Context arm:  {sum(1 for r in recs if r.answer(CONTEXT) is not None)}/{requested}")
    print(f"  Baseline:     {sum(1 for r in recs if r.answer(BASELINE) is not None)}/{requested}")
    if errors := sum(1 for r in recs if r.error):
        print(f"  Errors:       {errors}")


def register(sub, positive_int) -> None:
    """Add the `answers` subcommand group."""
    answers_p = sub.add_parser("answers", help="Answer generation")
    answers_sub = answers_p.add_subparsers(dest="answers_cmd", required=True)

    # answers generate
    gen_a_p = answers_sub.add_parser("generate", help="Generate context-arm and baseline answers")
    gen_a_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    gen_a_p.add_argument("--questions", required=True, help="Path to questions JSON file")
    cli_flags.add(gen_a_p, "run_name", "--name", default=None, dest="run_id", metavar="NAME",
                  help="Run name for multi-model comparison (e.g. gpt4o). "
                       "Sets output to results/{product}_{name}/answers/{product}.json")
    cli_flags.add(gen_a_p, "output", "--out", dest="output", default=None, help="Output file (default: answers/{product}.json)")
    add_model_flag(
        gen_a_p, "--model", dest="model", provider_dest="provider",
        providers=CALLER_CHOICES, default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
        help="LLM model for answering",
    )
    cli_flags.add(gen_a_p, "tokens", "--retrieval-tokens", metavar="N", type=positive_int, default=DEFAULT_MAX_TOKENS_PER_QUESTION,
                  dest="max_tokens", help="Max tokens to retrieve per question")
    gen_a_p.add_argument("--top-k", type=positive_int, default=None, help=f"Number of docs to retrieve before reranking (default from config/products.yaml retrieval.top_k or {DEFAULT_RETRIEVAL_TOP_K})")
    gen_a_p.add_argument("--rerank-threshold", type=float, default=0.3, help="Min relevance score (0-1) to keep docs")
    gen_a_p.add_argument("--debug-retrieval", action="store_true", help="Include retrieval metadata in output")
    gen_a_p.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY, help="Parallel API calls (default: 5)")
    gen_a_p.add_argument("--doc-source", default="context7",
                         help="Documentation source: 'context7' (default), 'local:<path>', 'url:<url>', "
                              "'none' (baseline answers only)")
    gen_a_p.add_argument("--context7-id", default=None, dest="context7_id",
                         help="Explicit Context7 library ID. Overrides auto-resolution.")
    gen_a_p.add_argument("--ragas", action="store_true",
                         help="Run RAGAS meta-evaluation after answer generation and save alongside answers.")
    gen_a_p.add_argument("--ragas-model", default=DEFAULT_JUDGE_MODEL,
                         help=f"LLM for RAGAS judge (default: {DEFAULT_JUDGE_MODEL})")
    gen_a_p.add_argument("--ragas-provider", default=DEFAULT_JUDGE_PROVIDER,
                         choices=["openai", "anthropic"],
                         help=f"Provider for RAGAS judge LLM (default: {DEFAULT_JUDGE_PROVIDER})")
    gen_a_p.set_defaults(func=cmd_answers_generate)
