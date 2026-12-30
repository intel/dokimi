# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval questions generate|analyze|refine` inside the run directory of ``--out-dir`` (#94 R2, R-18;
docs/run-directories.md), kept out of commands/questions.py, which is at its size cap: the calls, the save of the
artifact, where ``output_path`` puts it, and the cell's result.v1 status (commands/datagen_rundir.py); with the
validation stats and the failed-call status they print and set."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict

from dokimi.commands._output import exit_on_rejected, exit_on_unwritable
from dokimi.commands.datagen_rundir import LeafRun, invalid_if_rejected
from dokimi.commands.datagen_rundir import output_path as out_path
from dokimi.eval.call_counts import Calls, total
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError


QUALITY_REPORT = "reports/{product}_question_quality.json"  # where `eval questions analyze` saves without --out


def record_question_call_results(state: dict[str, Any], failed: int, total: int) -> None:
    """Set the envelope status from the result of each paid classification or vote."""
    state["data"]["failed_calls"] = failed
    if failed:
        state["status"] = "failed" if failed == total else "partial"
        state["reason"] = f"{failed} of {total} model calls failed"


def print_validation_stats(stats: Dict[str, Any]) -> None:
    """Print what `validate_and_dedupe` actually did, including the no-ops."""
    print("✓ Validation complete:")
    print(f"  Initial: {stats['initial_count']}")
    print(f"  After validation: {stats['after_validation']}")
    print(f"  After deduplication: {stats['after_deduplication']}")
    print(f"  Removed (low score): {stats['removed_low_score']}")
    print(f"  Removed (duplicates): {stats['removed_duplicates']}")
    if stats["embedding_provider"] == "none":
        print("  Embeddings: none")
    else:
        print(f"  Embeddings: {stats['embedding_provider']}"
              f":{stats['embedding_model']} @ {stats['similarity_threshold']}")
    if not stats["after_prefilter"]:
        # Nothing reached the scorer, so nothing "passed through" either.
        print("  ⚠ No questions left to validate (none generated, or all "
              "removed by the synthetic-framing pre-filter)")
    elif not stats["validation_performed"]:
        print("  ⚠ NO questions were scored — all passed through unvalidated")
    elif stats["unscored_questions"]:
        print(f"  ⚠ {stats['unscored_questions']} questions passed through "
              f"unscored (validation call failed)")
    if not stats["deduplication_performed"]:
        reason = f" ({stats['deduplication_error']})" if stats.get("deduplication_error") else ""
        print(f"  ⚠ Deduplication did NOT run{reason} — duplicates were kept")


def generate_into(args: argparse.Namespace, subject: str, personas: list, topics: list,
                  run: LeafRun | None) -> tuple[list, Path, Calls]:
    """The generation, the optional validation and the save of `eval questions generate`, in the run directory
    of --out-dir when given, whose cell it records: ``inconclusive`` with questions, ``infra_error`` with none,
    ``invalid`` for a set the save refuses. Returns the set, its path and the model calls lost and kept."""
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

    # A stand-in generator or validator (tests) may not count its calls.
    made = [generator, validator] if args.validate else [generator]
    calls = total(Calls(getattr(m, "failed_calls", 0), getattr(m, "kept_calls", 0)) for m in made)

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
    return questions, output_path, calls


def refuse_shared_ids(refiner, raw: list, path: str) -> None:
    """Exit 2 before `eval questions refine` opens a run directory when two records of one id outlast its filters,
    which its save would refuse; a repeat the filters drop is repaired (docs/methodology.md)."""
    from dokimi.artifacts import listed_ids, shared_question_ids
    from dokimi.question_ids import rows_of

    if not shared_question_ids({"questions": raw}):
        return
    if shared := shared_question_ids({"questions": refiner.clean(raw)[0].questions}):
        at = rows_of((q.get("id") for q in raw), shared[0])
        raise InputError(f"--questions {path}: duplicate question ids {listed_ids(shared)}; {shared[0]!r} is the id of "
                         f"questions {at}; give each record an id of its own, or drop the repeated record")


def check_fillable(refiner, raw: list, before_fill) -> None:
    """Exit 2 before `eval questions refine --fill-gaps` opens its run directory when the cleaned set has gaps
    and ``before_fill`` refuses it, as the refinement would before its first call: a refused input leaves no
    failed directory to remove (docs/run-directories.md, `eval questions`)."""
    from dokimi.artifacts import ArtifactValidationError

    report, gaps = refiner.clean(raw)
    if not gaps:
        return
    try:
        before_fill(report.questions)
    except ArtifactValidationError as exc:
        raise InputError(str(exc)) from exc


def refine_into(args: argparse.Namespace, refiner, raw: list, before_fill, run: LeafRun | None) -> tuple[Path, Any]:
    """The refinement (with its gap fill) and the save of `eval questions refine`, in the run directory of
    --out-dir when given, whose cell it records: ``inconclusive``, ``infra_error`` when every gap-fill call failed,
    or ``invalid`` for a set the save refuses. Returns the saved path and the refiner's report."""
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
        detail = f"{len(report.questions)} questions"
        if report.fill_calls:
            detail += f"; {report.fill_failed} of {report.fill_calls} gap-fill calls failed"
        run.made(report.fill_failed < report.fill_calls or not report.fill_calls, detail)
    return out, report


def analyze_into(args: argparse.Namespace, analyzer, questions: list, state: dict[str, Any],
                 run: LeafRun | None) -> Path:
    """The classification calls, the summary and the report's save of `eval questions analyze`, in the run
    directory of --out-dir when given, whose cell it records: ``inconclusive``, or ``infra_error`` when every
    call failed. ``state`` gets the --json data, as before."""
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

    output_path = out_path(args, run, "question_quality", QUALITY_REPORT.format(product=args.product))
    with exit_on_unwritable(output_path), exit_on_rejected("question_quality"), \
            invalid_if_rejected(run, "question_quality"):
        analyzer.save_report(report, output_path)
    print(f"\n✅ Full report saved to {output_path}")
    state.update(data={"product": args.product, "total": report.total, "trivial_count": report.trivial_count,
                       "trivial_pct": report.trivial_pct, "diversity_score": report.diversity_score,
                       "difficulty_distribution": dist, "recommendations": report.recommendations},
                 artifacts={"out": str(output_path)})
    failed = sum(q["error"] is not None for q in report.questions)
    record_question_call_results(state, failed, report.total)
    if run is not None:
        run.made(failed < report.total or not report.total,
                 f"{report.total - failed} of {report.total} questions classified")
    return output_path
