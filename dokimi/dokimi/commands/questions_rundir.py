# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval questions generate|analyze|refine` inside the run directory of ``--out-dir`` (#94 R2, R-18;
docs/run-directories.md), kept out of commands/questions.py, which is at its size cap: the calls, the save of the
artifact, where ``output_path`` puts it, and the cell's result.v1 status (commands/datagen_rundir.py)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from dokimi.commands._output import exit_on_rejected, exit_on_unwritable
from dokimi.commands.datagen_rundir import LeafRun
from dokimi.commands.datagen_rundir import output_path as out_path
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError


def generate_into(args: argparse.Namespace, subject: str, personas: list, topics: list,
                  run: LeafRun | None) -> tuple[list, Path]:
    """The generation, the optional validation and the save of `eval questions generate`, in the run directory
    of --out-dir when given, whose cell it records: ``inconclusive`` with questions, ``infra_error`` with none,
    ``invalid`` for a set the save refuses."""
    from dokimi.commands.questions import print_validation_stats
    from dokimi.questions import QuestionGenerator, QuestionValidator

    # Generate questions
    print(f"Generating questions using {args.provider}/{args.model}...")
    generator = QuestionGenerator(model=args.model, provider=args.provider)

    questions = generator.generate_questions(
        library_name=subject,
        personas=personas,
        topics=topics,
        questions_per_topic=args.count
    )

    print(f"✓ Generated {len(questions)} questions")

    # Validate and dedupe (optional)
    if args.validate:
        print("Validating and deduplicating...")
        validator = QuestionValidator(
            llm_model=args.model,
            llm_provider=args.provider,
            threshold=60,
            embedding_provider=args.embeddings,
        )

        questions, stats = validator.validate_and_dedupe(subject, questions)

        print_validation_stats(stats)

    # Save output
    output_path = out_path(args, run, "questions", f"questions/{args.product}.json")
    try:
        with exit_on_unwritable(output_path):
            generator.save_questions(questions, output_path, product=args.product)
    except ValueError as exc:  # ArtifactValidationError: the generated set is not valid v2
        print(f"Error: {exc}", file=sys.stderr)
        if run is not None:
            run.record("invalid", f"the generated set is not valid: {exc}")
        sys.exit(EXIT_FAILURE)
    if run is not None:
        run.made(bool(questions), f"{len(questions)} questions")
    return questions, output_path


def refine_into(args: argparse.Namespace, refiner, raw: list, before_fill, run: LeafRun | None) -> Path:
    """The refinement (with its gap fill) and the save of `eval questions refine`, in the run directory of
    --out-dir when given, whose cell it records: ``inconclusive``, or ``invalid`` for a set the save refuses."""
    from dokimi.artifacts import ArtifactValidationError
    from dokimi.questions.artifact import save_questions_artifact

    try:
        report = refiner.refine(raw, before_fill=before_fill)
    except ArtifactValidationError as exc:  # the input set cannot be gap-filled (refused by before_fill)
        raise InputError(str(exc)) from exc
    print(report.summary())

    out = out_path(args, run, "questions", f"questions/{args.product}_refined.json")
    try:
        with exit_on_unwritable(out):
            save_questions_artifact({
                "library": args.product,
                "total": len(report.questions),
                "difficulty_distribution": report.difficulty_after,
                "questions": report.questions,
            }, out)
    except ValueError as exc:  # ArtifactValidationError: the refined set is not valid v2
        print(f"Error: {exc}", file=sys.stderr)
        if run is not None:
            run.record("invalid", f"the refined set is not valid: {exc}")
        sys.exit(EXIT_FAILURE)
    if run is not None:
        run.made(True, f"{len(report.questions)} questions")
    return out


def analyze_into(args: argparse.Namespace, analyzer, questions: list, state: dict[str, Any],
                 run: LeafRun | None) -> Path:
    """The classification calls, the summary and the report's save of `eval questions analyze`, in the run
    directory of --out-dir when given, whose cell it records: ``inconclusive``, or ``infra_error`` when every
    call failed. ``state`` gets the --json data, as before."""
    from dokimi.commands.questions import _record_question_call_results

    report = analyzer.analyze(questions, library_name=args.product)

    # Print summary
    dist = report.difficulty_distribution
    print(f"─── Quality Report: {args.product} ───")
    print(f"Total questions : {report.total}")
    print(f"Difficulty      : beginner={dist.get('beginner',0)}  intermediate={dist.get('intermediate',0)}  advanced={dist.get('advanced',0)}")
    print(f"Trivial         : {report.trivial_count} ({report.trivial_pct}%)")
    print(f"Diversity score : {report.diversity_score:.3f}  (1.0 = perfectly balanced)")
    print()
    print("Recommendations:")
    for rec in report.recommendations:
        print(f"  • {rec}")

    if report.trivial_questions:
        print(f"\nTrivial questions ({len(report.trivial_questions)}):")
        for q in report.trivial_questions[:5]:
            print(f"  - {q}")
        if len(report.trivial_questions) > 5:
            print(f"  … and {len(report.trivial_questions) - 5} more (see report file)")

    output_path = out_path(args, run, "question_quality", f"reports/{args.product}_question_quality.json")
    with exit_on_unwritable(output_path), exit_on_rejected("question_quality"):
        analyzer.save_report(report, output_path)
    print(f"\n✅ Full report saved to {output_path}")
    state.update(data={"product": args.product, "total": report.total, "trivial_count": report.trivial_count,
                       "trivial_pct": report.trivial_pct, "diversity_score": report.diversity_score,
                       "difficulty_distribution": dist, "recommendations": report.recommendations},
                 artifacts={"out": str(output_path)})
    failed = sum(q["error"] is not None for q in report.questions)
    _record_question_call_results(state, failed, report.total)
    if run is not None:
        run.made(failed < report.total or not report.total,
                 f"{report.total - failed} of {report.total} questions classified")
    return output_path
