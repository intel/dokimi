# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""CLI for reviewable skill candidates."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from dokimi import cli_flags, cli_output
from dokimi.cli_model_ref import add_model_flag
from dokimi.defaults import DEFAULT_ANSWER_PROVIDER, DEFAULT_JUDGE_PROVIDER, JUDGE_MODEL_FOR_PROVIDER
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError
from dokimi.llm import ANSWER_PROVIDERS, LLM
from dokimi.llm_providers import CALLER_CHOICES

if TYPE_CHECKING:
    from dokimi.eval.arms_run import ArmsRunConfig
    from dokimi.external.skill_holdout import HoldoutResult
    from dokimi.external.skillopt import ProposalResult


def register_propose(sub, positive_int) -> None:
    from dokimi.eval.judge import JUDGE_PROVIDERS

    parser = sub.add_parser("propose", help="Draft skill edits with SkillOpt, GEPA or both")
    parser.add_argument("skill", type=Path, help="Seed SKILL.md or its bundle directory")
    parser.add_argument("--engine", choices=("skillopt", "gepa", "hybrid"), default="skillopt",
                        help="One SkillOpt proposal, GEPA search, or GEPA search with SkillOpt proposals")
    parser.add_argument("--training", type=Path,
                        help="Training-only judged arms.v1 for the exact seed (skillopt mode)")
    parser.add_argument("--training-questions", type=Path,
                        help="Matching reference-scored training question set (skillopt mode)")
    parser.add_argument("--skillopt-python", type=Path,
                        help="Separate SkillOpt interpreter (skillopt and hybrid modes)")
    parser.add_argument("--train-questions", type=Path, help="Training question set (gepa and hybrid modes)")
    parser.add_argument("--validation-questions", type=Path, help="Separate validation question set for search")
    parser.add_argument("--holdout-questions", type=Path, help="Separate question set for evaluating the frozen draft")
    parser.add_argument("--product", help="Product for search and holdout evaluation")
    parser.add_argument("--grounded-from-topics", action="store_true", help="Use expected topics as judge references")
    parser.add_argument("--answer-max-output-tokens", type=positive_int, default=12000,
                        help="Search and holdout answer token ceiling (default: 12000)")
    parser.add_argument("--max-evals", type=positive_int, default=60,
                        help="GEPA metric-call stopping threshold (default: 60)")
    parser.add_argument("--max-proposals", type=positive_int, default=3,
                        help="Maximum GEPA proposal attempts (default: 3)")
    add_model_flag(parser, "--answerer", dest="answer_model", provider_dest="answer_provider",
                   providers=CALLER_CHOICES, default_model=None, default_provider=DEFAULT_ANSWER_PROVIDER,
                   help="Search and holdout answer model")
    add_model_flag(parser, "--judge", dest="judge_model", provider_dest="judge_provider",
                   providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
                   named_dest="judge_provider_named", help="Search and holdout judge model")
    parser.add_argument("--out-dir", required=True, type=Path,
                        help="New directory for the report, candidate bundle and diff")
    parser.add_argument("--max-examples", type=positive_int, default=6,
                        help="Maximum examples per proposal (default: 6, cap: 12)")
    parser.add_argument("--max-edits", type=positive_int, default=4,
                        help="Maximum edits per SkillOpt proposal (default: 4, cap: 12)")
    add_model_flag(
        parser, "--model", dest="model", provider_dest="provider", required=True,
        providers=ANSWER_PROVIDERS, default_model=None, default_provider=DEFAULT_JUDGE_PROVIDER,
        help="Optimizer model. The selected provider receives the seed and sampled training evidence",
    )
    cli_flags.add(parser, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=8192,
                  help="Optimizer reply token ceiling (default: 8192)")
    parser.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=cmd_skill_propose, emits_cli_output=True, cli_kind="skill propose",
                        defer_judge_default=True)


def _arms_config(args: argparse.Namespace) -> ArmsRunConfig:
    from dokimi.eval.arms_run import ArmsRunConfig, JUDGE_PROVIDER_DEFAULT

    if not (args.product and args.answer_model):
        raise InputError("Search and holdout evaluation need --product and --answerer")
    return ArmsRunConfig(
        product=args.product, model=args.answer_model, provider=args.answer_provider,
        judge=True, judge_model=args.judge_model,
        judge_provider=args.judge_provider if args.judge_provider_named else JUDGE_PROVIDER_DEFAULT,
        grounded_from_topics=args.grounded_from_topics, judge_context="baseline",
        max_tokens=args.answer_max_output_tokens,
    )


def _judged_config(args: argparse.Namespace) -> ArmsRunConfig:
    """Arms settings for search or holdout; warns when the optimizer that writes the draft is also its judge."""
    from dokimi.model_names import warn_judge_independence

    config = _arms_config(args)
    warn_judge_independence(args.provider, args.model, config.judge_provider, config.judge_model,
                            context="skill propose", roles=("optimizer", "judge"))
    return config


def _search(args: argparse.Namespace, model: LLM,
            check_training: Callable[[dict[str, str]], None] | None) -> ProposalResult:
    from dokimi.external.skill_search import SearchConfig, search

    if args.training is not None:
        raise InputError("--training supplies frozen evidence for --engine skillopt. Use --train-questions for search")
    if args.training_questions is not None:
        raise InputError("--training-questions applies to --engine skillopt. Use --train-questions for search")
    if not (args.train_questions and args.validation_questions):
        raise InputError("Search needs --train-questions and --validation-questions")
    if args.engine == "gepa" and args.skillopt_python is not None:
        raise InputError("--skillopt-python applies to skillopt and hybrid modes")
    return search(args.skill, args.out_dir, model, SearchConfig(
        train=args.train_questions, validation=args.validation_questions, arms=_judged_config(args), max_evals=args.max_evals,
        max_proposals=args.max_proposals, max_examples=args.max_examples, edit_budget=args.max_edits,
        skillopt_python=args.skillopt_python,
    ), check_training=check_training)


def _generate(args: argparse.Namespace, *,
              check_training: Callable[[dict[str, str]], None] | None = None) -> ProposalResult:
    from dokimi.external.skillopt import propose

    if args.engine != "gepa" and args.skillopt_python is None:
        raise InputError(f"--engine {args.engine} requires --skillopt-python")
    model = LLM(model=args.model, provider=args.provider, max_tokens=args.max_output_tokens)
    if args.engine != "skillopt":
        return _search(args, model, check_training)
    if args.training is None:
        raise InputError("--engine skillopt requires --training")
    if args.train_questions is not None or args.validation_questions is not None:
        raise InputError("--engine skillopt reads its evidence from --training; run a separate held-out assessment")
    return propose(
        args.skill, args.training, args.out_dir, python=args.skillopt_python,
        model=model, max_examples=args.max_examples, edit_budget=args.max_edits,
        training_questions=args.training_questions, check_training=check_training,
    )


def _with_holdout(args: argparse.Namespace) -> tuple[ProposalResult, HoldoutResult | None]:
    from dokimi.external.skill_arms import prepare
    from dokimi.external.skill_holdout import Holdout, load_examples
    from dokimi.external.skillopt import _load_seed, write_bundle

    config = _judged_config(args) if args.engine == "skillopt" else _arms_config(args)
    holdout = Holdout(args.holdout_questions, load_examples(args.holdout_questions, "--holdout-questions"), config)
    skill, source = _load_seed(args.skill, args.out_dir)
    try:
        with TemporaryDirectory(prefix="dokimi-holdout-") as temp:
            root = Path(temp)
            seed = root / "seed" / skill.name
            seed.parent.mkdir()
            write_bundle(seed, skill, source)
            prepare(config, ["baseline", f"skill:{seed}"], list(holdout.questions.values()))
            generated = argparse.Namespace(**(vars(args) | {"skill": seed}))
            proposal = _generate(generated, check_training=holdout.check_training)
            if proposal.stop_reason is not None:
                return proposal, None
            draft = None
            if proposal.candidate:
                draft = root / "draft" / skill.name
                draft.parent.mkdir()
                bundle, text = _load_seed(args.out_dir / skill.name, root / "unused")
                write_bundle(draft, bundle, text)
            result = holdout.evaluate(seed, draft, args.out_dir, seed_source=skill.path.parent)
    except OSError as exc:
        raise InputError(f"Cannot prepare or save holdout evaluation: {exc}") from exc
    return proposal, result


def cmd_skill_propose(args: argparse.Namespace) -> None:
    holdout = None
    with cli_output.quiet_stdout() if args.json else nullcontext():
        if args.holdout_questions is not None:
            proposal, holdout = _with_holdout(args)
        else:
            proposal = _generate(args)
    report = str(args.out_dir / "proposal.md")
    stop_reason = proposal.stop_reason or (holdout.stop_reason if holdout is not None else None)
    if args.json:
        artifacts = {"report": report}
        data: dict[str, bool | str | int | tuple[str, ...]] = {
            "candidate": proposal.candidate, "proposal_tokens": proposal.spend.total_tokens,
        }
        if proposal.rejections:
            data["rejections"] = proposal.rejections
        if proposal.candidate:
            artifacts["diff"] = str(args.out_dir / "proposal.diff")
        if holdout is not None:
            artifacts.update(holdout.artifacts)
            data["holdout_status"] = holdout.status
        spend = proposal.spend + holdout.spend if holdout is not None else proposal.spend
        cli_output.emit_leaf("skill propose", data, artifacts=artifacts,
                             status="partial" if stop_reason is not None else "complete",
                             reason=stop_reason, cost=cli_output.cost_of(spent_usd=spend.usd, calls=spend.calls))
    elif stop_reason is None:
        print(f"{'Candidate' if proposal.candidate else 'No candidate'}: {report}")
        if holdout is not None:
            print(f"Held-out evaluation: {holdout.status}")
    if stop_reason is not None:
        stage = "Skill search" if proposal.stop_reason is not None else "Held-out evaluation"
        print(f"{stage} stopped: {stop_reason}. Report: {report}", file=sys.stderr)
        raise SystemExit(EXIT_FAILURE)
