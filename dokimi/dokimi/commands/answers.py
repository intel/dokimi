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
from dokimi.commands.evaluate import _require_ragas, _run_ragas_eval
from dokimi.eval.arms_refusals import refuse_knowledge_provider
from dokimi.records import KNOWLEDGE_INTENT, PAIRED_INTENT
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
from dokimi.utils import InputError


def _load_runtime_config() -> dict:
    import yaml

    from dokimi.config import runtime_config_path

    config_path = runtime_config_path()
    if not config_path.exists():
        return {}
    try:
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read {config_path}: {exc}") from exc
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: a bad date; RecursionError: deep nesting
        raise InputError(f"invalid YAML in {config_path}: {exc}") from exc
    if loaded is not None and not isinstance(loaded, dict):
        raise InputError(f"expected a mapping in {config_path}")
    config = loaded or {}
    for key in ("products", "retrieval"):
        if config.get(key) is not None and not isinstance(config[key], dict):
            raise InputError(f"'{key}' in {config_path} must be a mapping")
    return config


def _load_questions(path: str) -> list:
    from dokimi.questions.artifact import load_questions

    try:
        return load_questions(path).questions
    except ValueError as exc:  # ArtifactValidationError: names the record and the fix
        raise InputError(str(exc)) from exc
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc.strerror or exc}") from exc


def _output_path(args: argparse.Namespace) -> Path:
    if args.output:
        return Path(args.output)
    if getattr(args, "run_id", None):
        return Path(f"results/{args.product.lower()}_{args.run_id}/answers/{args.product}.json")
    return Path(f"answers/{args.product}.json")


def cmd_answers_generate(args: argparse.Namespace) -> None:
    """Generate context-arm and baseline answers for questions."""
    if getattr(args, "ragas", False):
        _require_ragas()
    from dokimi.eval import Answerer
    from dokimi.mcp.factory import (
        create_doc_source_client,
        require_local_doc_source,
        resolve_library_id_for_product,
    )

    config = _load_runtime_config()
    _retrieval_cfg = config.get("retrieval") or {}
    if args.top_k is None:
        args.top_k = _retrieval_cfg.get("top_k", DEFAULT_RETRIEVAL_TOP_K)
        if isinstance(args.top_k, bool) or not isinstance(args.top_k, int) or args.top_k < 1:
            raise InputError(f"retrieval.top_k in the config must be a positive integer, "
                             f"got {args.top_k!r}")

    questions = _load_questions(args.questions)
    print(f"Loaded {len(questions)} questions from {args.questions}")

    # Setup documentation source client
    doc_source = getattr(args, "doc_source", "context7")
    print(f"Documentation source: {doc_source}")
    context7_id = getattr(args, "context7_id", None)
    if doc_source == "none":
        # Baseline only: imported evals (`eval import`) are asked without doc context.
        refuse_knowledge_provider(args.provider)
        mcp_client, library_id = None, args.product
    else:
        require_local_doc_source(doc_source)
        mcp_client = create_doc_source_client(doc_source)
        if context7_id:
            print(f"Using explicit Context7 library ID: {context7_id}")
        try:
            library_id = resolve_library_id_for_product(
                args.product, mcp_client, explicit_id=context7_id
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

    print(f"Generating answers for {args.product} (library_id={library_id})")
    print(f"Using model: {args.provider}/{args.model}")

    # Generate answers
    answerer = Answerer(
        mcp_client=mcp_client,
        model=args.model,
        provider=args.provider,
        top_k=args.top_k,
        rerank_threshold=args.rerank_threshold,
        debug_retrieval=args.debug_retrieval
    )

    answerer.run_intent = KNOWLEDGE_INTENT if doc_source == "none" else PAIRED_INTENT
    output_path = _output_path(args)
    try:
        answers = answerer.generate_answers(
            library_name=args.product,
            library_id=library_id,
            questions=questions,
            max_tokens_per_question=args.max_tokens,
            output_path=output_path,
            concurrency=args.concurrency,
        )

        # generate_answers already saves incrementally to output_path after each
        # question, so the final write here is a safety flush only (ensures the
        # file reflects any last-second ordering fix).
        answerer.save_answers(answers, output_path)
    except OSError as exc:
        raise InputError(f"cannot write {output_path}: {exc.strerror or exc}") from exc
    print(f"\n✅ Saved answers to {output_path}")
    if getattr(answerer, "stop_error", None) is not None:  # the file is complete for what was asked, not for the run
        print(f"Error generating answers: stopped after {len(answers)} of {len(questions)} questions: "
              f"{answerer.stop_error}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)

    # Optional RAGAS meta-evaluation (--ragas flag)
    if getattr(args, "ragas", False):
        _run_ragas_eval(answers, output_path, args)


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
