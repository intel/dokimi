# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval import`, `eval score reference` and `eval native-import`: answer-only eval formats.

Inspect AI, OpenAI evals, skill-creator evals.json and promptfoo sets are imported as
questions.v2 with ``grading`` checks, answered by the answer track (``answers generate`` or
``arms run``) and scored by ``eval score reference``. A native tool's own log is read by
``eval native-import`` so its completions and verdicts sit next to dokimi's.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi import cli_flags
from dokimi.cli_model_ref import add_model_flag
from dokimi.files import InputError, read_json_input

if TYPE_CHECKING:
    from dokimi.commands.score_rundir import PathOf, ScoreRun
    from dokimi.eval.call_counts import Calls


def cmd_questions_import(args: argparse.Namespace) -> None:
    from dokimi.questions.artifact import save_questions_artifact
    from dokimi.task_formats.imports import import_path

    options = {k: getattr(args, k) for k in ("scorer", "task", "grader") if getattr(args, k)}
    try:
        imported = import_path(Path(args.path), fmt=args.format, **options)
    except ValueError as e:
        raise InputError(str(e)) from e
    try:
        save_questions_artifact(imported.artifact(), args.output)
    except OSError as exc:  # -o names a directory, or sits under one that takes no write (#1961)
        raise InputError(f"cannot write {args.output}: {exc.strerror or exc}") from exc
    print(json.dumps(imported.report(), indent=2))
    print(f"Wrote {len(imported.questions)} questions to {args.output}")


def _ask(args: argparse.Namespace):
    if args.no_judge:
        return None
    from dokimi.eval.judge import judge_ask

    return judge_ask(args.judge_model, args.judge_provider)


def cmd_eval_reference(args: argparse.Namespace) -> None:
    """Score answers against the questions' grading checks: in a run directory, or into the one file ``--out``
    names (docs/run-directories.md)."""
    from dokimi.commands.lost_calls import exit_if_lost
    from dokimi.commands.score_rundir import refuse_run_flags, score_into, task_of
    from dokimi.questions.artifact import load_questions

    refuse_run_flags(args, "eval")
    data = read_json_input(args.answers, flag="--answers")
    try:
        questions = load_questions(args.questions, flag="--questions").artifact.get("questions") or []
    except ValueError as e:  # ArtifactValidationError: names the record and the fix
        raise InputError(str(e)) from e
    if not args.no_judge:
        from dokimi.model_names import warn_recorded_self_judge

        warn_recorded_self_judge(data, [(args.judge_model, args.judge_provider)], "eval score reference")
    _refuse_ungraded(args, data, questions)

    saved: list[tuple[Calls, Path]] = []

    def scored(path_of: PathOf, scoring: ScoreRun | None) -> None:
        result, output = _score_into(args, data, questions, path_of)
        saved.append((result.calls, output))
        if scoring is not None:
            count = sum(t.n for t in result.tally.values())  # an errored or unscored grade is not in n
            scoring.scored(count, f"{count} grades scored over {len(result.evaluations)} answers, "
                                  f"{len(result.missing)} with no grading block")

    judge = None if args.no_judge else f"{args.judge_provider}/{args.judge_model}"
    score_into(args, scored, leaf="reference", judge=judge, task=task_of(data, None, args.answers),
               inputs=[("--answers", args.answers), ("--questions", args.questions)])
    if getattr(args, "exit_on_lost_calls", True):  # `skill pilot` runs this as a step and reports after it
        calls, output = saved[0]  # counted by check: each judged check asks the judge twice
        exit_if_lost(calls.lost, calls.kept, "judge check(s) failed", output)


def _refuse_ungraded(args: argparse.Namespace, data, questions: list) -> None:
    """Exit 2 before any judge call and the run directory when no answered question has a grading block."""
    from dokimi.eval.reference_run import any_graded

    try:
        graded = any_graded(data, questions, source=args.answers)
    except ValueError as e:  # a malformed answers file: the refusal score gives it
        raise InputError(str(e)) from e
    if not graded:
        raise InputError("no answered question has a grading block in --questions")


def _score_into(args: argparse.Namespace, data, questions: list, path_of: PathOf):
    """Score ``data`` and save the artifact of its kind (``eval`` or ``arms``) at ``path_of(kind)``."""
    from dokimi.artifacts import save_artifact
    from dokimi.eval.reference_run import artifact, questions_digest, score

    try:
        result = score(data, questions, ask=_ask(args), source=args.answers, concurrency=args.concurrency)
    except ValueError as e:
        raise InputError(str(e)) from e
    if not result.evaluations:
        raise InputError("no answered question has a grading block in --questions")
    judge_model = None if args.no_judge else args.judge_model
    judge_provider = None if args.no_judge else args.judge_provider
    kind, payload = artifact(result, data, judge_model=judge_model, judge_provider=judge_provider,
                             questions_path=str(args.questions), questions_sha256=questions_digest(questions))
    output = path_of(kind)
    save_artifact(kind, payload, output)
    for name, tally in result.tally.items():
        print(f"{name}: {json.dumps(tally.as_dict())}")
    if result.missing:
        print(f"{len(result.missing)} answered questions had no grading block")
    print(f"Wrote {kind} artifact to {output}")
    return result, output


def cmd_eval_native_import(args: argparse.Namespace) -> None:
    from dokimi.artifacts import save_artifact
    from dokimi.commands._output import check_artifact_output
    from dokimi.task_formats.imports.native_logs import read_log

    # An output that cannot be written is exit 2 before any work (docs/quickstart.md, "Exit codes").
    for out in (args.answers_out, args.eval_out):
        if out:
            check_artifact_output(out, keep_parents=False)
    try:
        run = read_log(Path(args.log))
    except ValueError as e:
        raise InputError(str(e)) from e
    save_artifact("answers", run.answers_artifact(), args.answers_out)
    if args.eval_out:
        save_artifact("eval", run.eval_artifact(), args.eval_out)
    from dokimi.records import records

    # A native run has one condition per record, so every score is that run's verdict.
    scores = [s for rec in records(run.evaluations, kind="evaluations") for s in rec.scores.values()]
    passed = [s.raw["passed"] for s in scores if s.raw.get("passed") is not None]
    rate = f"{sum(passed)}/{len(passed)}" if passed else "n/a"
    print(f"{run.tool} ({run.model}): {len(run.answers)} samples, native pass {rate}")


def register_import(eval_sub) -> None:
    p = eval_sub.add_parser(
        "import",
        help="Import an answer-only eval (Inspect samples/@task, OpenAI evals, skill-creator, promptfoo) "
             "as questions with grading checks")
    p.add_argument("path", help="Eval file (format detected as by `eval inspect`)")
    p.add_argument("--format", default=None, help="Force a format name (default: detected)")
    p.add_argument("--scorer", default=None, help="Inspect samples: scorer to translate (match, choice, ...)")
    p.add_argument("--task", default=None, help="Inspect @task file: which task function")
    p.add_argument("--grader", default=None,
                   help="OpenAI evals: registry YAML, or match|includes|fuzzy_match|json_match|modelgraded:<spec>")
    cli_flags.add(p, "output", "-o", "--out", dest="output", required=True, help="questions.v2 JSON to write")
    p.set_defaults(func=cmd_questions_import)


def register_eval(score_sub, eval_sub, positive_int) -> None:
    from dokimi.commands.score_rundir import add_run_flags
    from dokimi.defaults import DEFAULT_JUDGE_PROVIDER, JUDGE_MODEL_FOR_PROVIDER, JUDGE_MODEL_HELP
    from dokimi.eval.judge import JUDGE_PROVIDERS

    r = score_sub.add_parser("reference", help="Score answers against imported grading checks "
                                              "(match/exact/choice/... deterministic, judge checks via the judge)")
    r.add_argument("--answers", required=True, help="answers.v1 or arms output JSON")
    r.add_argument("--questions", required=True, help="Questions JSON from `eval import`")
    cli_flags.add(r, "output", "-o", "--out", dest="output", default=None,
                  help="Write the eval.v1 (answers) or arms (arms run) file here and no run directory")
    add_run_flags(r, "eval.v1.json (or arms.v1.json for an arms run)")
    add_model_flag(
        r, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    r.add_argument("--no-judge", action="store_true", help="Leave judge checks unscored (no model calls)")
    r.add_argument("--concurrency", type=positive_int, default=4, help="Answers scored in parallel")
    r.set_defaults(func=cmd_eval_reference)

    n = eval_sub.add_parser("native-import", help="Read an `inspect eval --log-format json` log or "
                                                  "`promptfoo eval -o out.json` output as answers + eval")
    n.add_argument("log", help="Native log JSON")
    n.add_argument("--answers-out", required=True, help="answers.v1 JSON to write (completions)")
    n.add_argument("--eval-out", default=None, help="eval.v1 JSON to write (the native verdicts)")
    n.set_defaults(func=cmd_eval_native_import)
