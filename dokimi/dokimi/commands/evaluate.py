# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""eval subcommand group: score, judge, and the eval sets (personas, questions, tasks, triggers, check)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi.commands import eval_coverage, eval_draft_evals, eval_graph, eval_install
from dokimi.llm import ANSWER_PROVIDERS
from dokimi.cli_types import non_negative_int
from dokimi.defaults import (
    ANSWERER_METHOD_VERSION,
    DEFAULT_CONCURRENCY,
    DEFAULT_JUDGE_MODEL,
    DEFAULT_JUDGE_PROVIDER,
    JUDGE_MODEL_FOR_PROVIDER,
    JUDGE_MODEL_HELP,
    answers_method_version,
)
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.eval.judge_validity import DEFAULT_MIN_ACCURACY, NoUsablePairs
from dokimi import cli_flags
from dokimi.commands._output import check_optional_output, save_artifact_or_exit
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_USAGE
from dokimi.files import InputError
from dokimi.model_names import warn_judge_independence, warn_recorded_self_judge
from dokimi.records import retrieval_of
from dokimi.commands._shared import require_ragas, run_ragas_eval, stop_if_priced
from dokimi.commands.lost_calls import exit_if_lost, panel_lost_exit
from dokimi.commands.score_rundir import PathOf, ScoreRun, add_run_flags, refuse_run_flags, score_into, task_of


_warn_judge_independence = warn_judge_independence


def _load_answers(path: str):
    """The answers artifact at ``path`` (read by dokimi/records.py); a RecordError (an InputError) if not."""
    from dokimi.artifacts import checked_if_stamped
    from dokimi.files import read_json_input
    from dokimi.records import RecordError, read

    try:
        data = read_json_input(path)
    except InputError as exc:
        raise RecordError(str(exc)) from exc
    checked_if_stamped("arms", data, path, flag="--answers")  # a stamped file is the artifact it names
    return read(data, source=str(path), section="answers")


def _print_left_out(rows: list, valid: list) -> None:
    """The mean covers only the questions in `valid`; say how many it leaves out, so it is not read as the whole set."""
    left_out = len(rows) - len(valid)
    if left_out:
        print(f"Questions left out (no quorum or no answer): {left_out}/{len(rows)}")


def _stop_of(answers_meta) -> dict:
    """The answers file's ``terminated`` block for the eval's ``run_metadata``: the report then says the run stopped."""
    return {"terminated": answers_meta["terminated"]} if answers_meta.get("terminated") else {}


def _print_panel_summary(results: list) -> None:
    """The context arm's own quality, not a comparison. Ask questions have their own rubric: counted, not averaged."""
    from dokimi.records import ASK, CONTEXT, records

    all_rows = list(records(results, kind="evaluations"))
    rows = [r for r in all_rows if r.expected_outcome != ASK]
    if len(rows) != len(all_rows):
        print(f"Ask questions left out (graded by the ask rubric): {len(all_rows) - len(rows)}")
    valid = [r.scores[CONTEXT] for r in rows if r.score(CONTEXT) is not None]
    if valid:
        mean_score = sum(s.aggregate or 0 for s in valid) / len(valid)
        # A question judged by one panelist has no spread, so no agreement score.
        agreed = [s.agreement for s in valid if s.agreement is not None]
        flagged = sum(1 for s in valid if s.raw.get("disagreement_flag", False))
        print(f"\n{'─'*50}")
        print(f"Panel score (context arm): {mean_score:.1f}/100")
        print("Mean agreement score:     " + (f"{sum(agreed) / len(agreed):.3f}  (1.0 = perfect)"
                                               if agreed else "n/a"))
        print(f"Disagreement flags:       {flagged}/{len(valid)} questions")
    _print_left_out(rows, valid)


def cmd_eval_panel_score(args: argparse.Namespace) -> None:
    """Score answers using a multi-judge panel (parallel, role-diverse judges)."""
    from dokimi.eval.panel import JudgePanel, JudgeConfig, DEFAULT_PANEL, JUDGE_ROLES

    # --judge-configs takes priority over --model/--roles
    # Format: "technical_expert:claude-sonnet-5-5:anthropic,developer_advocate:claude-opus-5-5:anthropic,doc_reviewer:gemini-2.0-flash:google"
    if getattr(args, "judge_configs", None):
        judges = []
        for entry in args.judge_configs.split(","):
            parts = entry.strip().split(":")
            if len(parts) != 3:
                raise InputError(f"--judge-configs entry '{entry}' must be 'role:model:provider'.")
            role, model, provider = parts
            if role not in JUDGE_ROLES:
                raise InputError(f"unknown role '{role}'. Valid: {list(JUDGE_ROLES)}")
            judges.append(JudgeConfig(role=role.strip(), model=model.strip(), provider=provider.strip(),
                                      temperature=args.judge_temperature))
        roles = [j.role for j in judges]
    else:
        roles = [r.strip() for r in args.roles.split(",")] if args.roles else DEFAULT_PANEL
        unknown = [r for r in roles if r not in JUDGE_ROLES]
        if unknown:
            raise InputError(f"unknown roles: {unknown}. Valid: {list(JUDGE_ROLES)}")
        judges = [JudgeConfig(role=r, model=args.model, provider=args.provider,
                              temperature=args.judge_temperature) for r in roles]

    panel = JudgePanel(judges=judges, concurrency=args.concurrency)

    run = _load_answers(args.answers)
    answers = list(run.records)

    answer_model = run.meta.get("model", "unknown")
    answer_provider = run.meta.get("provider", "unknown")
    if answer_model != "unknown" and answer_provider != "unknown":
        # one warning per judge model: the roles of the default panel share one
        for judge_provider, judge_model in dict.fromkeys((cfg.provider, cfg.model) for cfg in judges):
            _warn_judge_independence(
                answer_provider=answer_provider,
                answer_model=answer_model,
                judge_provider=judge_provider,
                judge_model=judge_model,
                context="eval score panel",
            )

    n_effective = min(len(answers), args.limit) if args.limit else len(answers)
    print(f"Panel evaluation: {n_effective} answers × {len(judges)} judges → {n_effective * len(judges)} LLM calls")
    print(f"Roles: {', '.join(roles)}\nModel: {args.provider}/{args.model}\n")

    output_path = Path(args.output) if args.output else Path(f"eval/{args.product}_panel.json")
    try:
        results = panel.evaluate_answers(answers, library_name=args.product,
                                         output_path=output_path,
                                         limit=getattr(args, "limit", None),
                                         run_metadata={"answer_model": answer_model,
                                                       "answer_provider": answer_provider,
                                                       **_stop_of(run.meta)})
    except OSError as exc:
        raise InputError(f"cannot write {output_path}: {exc.strerror or exc}") from exc

    _print_panel_summary(results)

    print(f"\n✅ Saved to {output_path}")
    panel_lost_exit(panel.judges, panel.judged, output_path)


def cmd_eval_score(args: argparse.Namespace) -> None:
    """Evaluate answers using LLM-as-judge."""
    from dokimi.eval import Judge
    from dokimi.runs.resolve import resolve

    refuse_run_flags(args, "eval")
    args.answers = resolve(args.answers, "answers", flag="--answers")
    run = _load_answers(args.answers)
    answers = list(run.records)
    print(f"Loaded {len(answers)} answers from {args.answers}")

    answer_model = run.meta.get("model", "unknown")
    answer_provider = run.meta.get("provider", "unknown")
    same_model_warning = False
    if answer_model != "unknown" and answer_provider != "unknown":
        same_model_warning = _warn_judge_independence(
            answer_provider=answer_provider,
            answer_model=answer_model,
            judge_provider=args.judge_provider,
            judge_model=args.judge_model,
            context="eval score pointwise",
        )

    try:
        method_version = answers_method_version(run.meta)
    except ValueError as exc:  # refused before any judge call is paid for
        raise InputError(f"{args.answers}: {exc}") from exc
    if method_version > ANSWERER_METHOD_VERSION:  # #228 steps 4c and 6: answered through ArmRunner
        print(f"Warning: {args.answers} has method version {method_version} (evaluate, benchmark, answers generate); "
              f"this judge is the version {ANSWERER_METHOD_VERSION} one (200-character doc snippets), so its scores "
              "are not comparable with an eval that evaluate or benchmark judged", file=sys.stderr)
    # Priced before the judge is built (its constructor builds a model client): a dry run or an over-cap plan stops here.
    if args.dry_run or args.max_usd is not None:
        from dokimi.eval.judge_plan import pointwise_prompts
        from dokimi.eval.judge_sampling import check_judge_sampling
        from dokimi.llm_providers import check_caller_provider

        check_judge_sampling(args.judge_provider, args.judge_model, args.judge_temperature, None)
        check_caller_provider(args.judge_provider)
        prompts = pointwise_prompts(answers, args.product, getattr(args, "judge_placeholder", False))
        if stop_if_priced(prompts, args=args, label=f"eval score pointwise, {args.judge_provider}/{args.judge_model}: "
                                                    f"{len(prompts)} judge calls"):
            return
    print(f"Evaluating with judge: {args.judge_provider}/{args.judge_model}")

    # Evaluate
    judge = Judge(
        model=args.judge_model,
        provider=args.judge_provider,
        temperature=args.judge_temperature,
        judge_placeholder=getattr(args, "judge_placeholder", False),
        # The eval says which answering method made the answers it judges; an unstamped file is legacy.
        answers_method_version=method_version,
        retrieval=retrieval_of(run.meta),
        run_metadata={
            "question_model": run.meta.get("question_model", "unknown"),
            "question_provider": run.meta.get("question_provider", "unknown"),
            "answer_model": answer_model,
            "answer_provider": answer_provider,
            "judge_model": args.judge_model,
            "judge_provider": args.judge_provider,
            "evaluator_independence_warning": same_model_warning,
            **({"run_intent": run.meta["run_intent"]} if run.meta.get("run_intent") else {}),
            **_stop_of(run.meta),
        },
    )

    def judged(path_of: PathOf, scoring: ScoreRun | None) -> None:
        from dokimi.records import records

        evaluations = _judge_into(judge, args, answers, path_of("eval"))
        # a row the judge scored on at least one side: an errored row, an answer error or a skipped
        # placeholder has none
        count = sum(1 for r in records(evaluations, kind="evaluations")
                    if any(r.score(condition) is not None for condition in r.scores))
        if scoring is not None:
            scoring.scored(count, f"{count} of {len(evaluations)} answers judged")
        exit_if_lost(sum(1 for e in evaluations if "error" in e), count, "answer(s) failed", path_of("eval"))

    score_into(args, judged, leaf="pointwise", judge=f"{args.judge_provider}/{args.judge_model}",
               task=task_of(run.meta, args.product, args.answers), inputs=[("--answers", args.answers)],
               settings=("judge_temperature", "judge_placeholder"))


def _judge_into(judge, args: argparse.Namespace, answers: list, output_path: Path) -> list:
    """Judge ``answers`` and save the ``eval.v1`` file at ``output_path``; a write that fails is an InputError."""
    from dokimi.records import RecordError

    try:
        evaluations = judge.evaluate_answers(args.product, answers, output_path=output_path,
                                             concurrency=args.concurrency)
        judge.save_evaluations(evaluations, output_path)
    except RecordError as exc:
        raise InputError(f"{args.answers}: {exc}") from exc
    except OSError as exc:
        raise InputError(f"cannot write {output_path}: {exc.strerror or exc}") from exc
    print(f"\n✅ Saved evaluations to {output_path}")
    return evaluations


def cmd_eval_ragas(args: argparse.Namespace) -> None:
    """Run standalone RAGAS meta-evaluation on an answers JSON."""
    require_ragas()
    run = _load_answers(args.answers)
    answers = list(run.records)
    print(f"Loaded {len(answers)} answers from {args.answers}")
    warn_recorded_self_judge(run.meta, [(args.ragas_model, args.ragas_provider)], "eval score ragas")

    class _Args:
        ragas_model = args.ragas_model
        ragas_provider = args.ragas_provider

    output_path = Path(args.answers)
    run_ragas_eval(answers, output_path, _Args())


def cmd_eval_grounding(args: argparse.Namespace) -> None:
    """Compute reference-free grounding/citation metrics (no LLM calls)."""
    from dokimi.eval.grounding import evaluate_grounding

    answers = _load_answers(args.answers).records
    result = evaluate_grounding(answers, threshold=args.threshold)

    summary = result["summary"]
    gs = summary["grounding_score"]
    print(f"Grounding over {summary['n_evaluated']} context-arm answers:")
    if gs["mean"] is not None:
        print(f"  grounding_score : {gs['mean']:.3f}  (95% CI {gs['lo']:.3f}–{gs['hi']:.3f})")
    print(f"  citation_rate   : {summary['citation_rate']:.3f}  (threshold {summary['threshold']})")

    if args.output:
        out = Path(args.output)
        save_artifact_or_exit("grounding", result, out, code=EXIT_USAGE)
        print(f"\n✅ Grounding report saved to {out}")


def _validity_judges(args: argparse.Namespace) -> list[tuple[str, str]]:
    """``(model, provider)`` of the judge, then of the escalation judge; none for a typed scorer."""
    if args.scorer != "judge":  # a typed scorer reads the answer and calls no judge
        return []
    from dokimi.commands._shared import pairwise_judges

    return pairwise_judges(args)  # the judges pairwise_judge(args) builds; one copy of the escalation default


def _judge_arg_problems(args: argparse.Namespace) -> None:
    """Refuse a flag combination that would report the wrong thing, before any file is read."""
    if args.mode != "pairwise" and (args.escalate_model or args.escalate_ties):
        # Silently ignoring it would report an absolute run as if escalation had been asked for.
        raise InputError("--escalate-model / --escalate-ties need --mode pairwise")
    if args.sequential:
        from dokimi.eval.judge_sequential import sprt_bounds

        try:
            sprt_bounds(args.min_accuracy)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
    # The judge modules load here, after the refusals and before the answers file is read,
    # as the command always did: a broken install is reported before any input is.
    from dokimi.eval.degrade import DEGRADATIONS  # noqa: F401
    from dokimi.eval.judge import Judge  # noqa: F401
    from dokimi.eval.judge_validity import judge_scorer, run_validity  # noqa: F401


def _judge_variants(args: argparse.Namespace) -> list[str]:
    """The degradations to check: ``--variants``, or every shipped one."""
    from dokimi.eval.degrade import DEGRADATIONS

    variants = [v.strip() for v in args.variants.split(",")] if args.variants else list(DEGRADATIONS)
    unknown = sorted(set(variants) - set(DEGRADATIONS))
    if unknown:
        raise InputError(f"unknown degradation(s): {unknown}; known: {sorted(DEGRADATIONS)}")
    return variants


def _validate_scorer(args: argparse.Namespace, answers: list, variants: list[str], library: str) -> str | None:
    """Validate scorer inputs without building a client; return the spec for a typed scorer."""
    if args.scorer not in ("judge", "typed") and not args.scorer.startswith("typed:"):
        raise InputError(f"unknown --scorer {args.scorer!r}; use 'judge' or 'typed:<backend>'")
    if args.context == "stored" and (args.scorer != "judge" or args.mode == "pairwise"):
        # Refused before any model is loaded: neither scorer has a context slot.
        what = "the typed scorer" if args.scorer != "judge" else "--mode pairwise"
        raise InputError(f"--context stored needs a judge that takes context; {what} does not")
    if args.scorer == "judge":
        return None
    if args.mode == "pairwise":
        # _score_pairs gives pair_scorer precedence, so the pairwise judge would grade
        # the pairs and the report would carry the typed arm's label.
        raise InputError("a typed scorer reads one answer at a time; it has no --mode pairwise")
    from dokimi.eval.degrade import build_pairs
    from dokimi.eval.typed_scorer import parse_spec

    spec = args.scorer.partition(":")[2] or "laya"
    try:
        parse_spec(spec)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    # Loading the model takes longer than building every pair, so find out
    # first whether there is anything to score.
    noop: dict = {}
    if not build_pairs(answers, n_bases=args.max_bases if args.sequential else args.bases,
                       seed=args.seed,
                       variants=variants, library=library, noop=noop):
        why = (f"every degradation left the answer unchanged (no-op pairs: {noop})"
               if noop else "too few answers, or all too short")
        raise InputError(f"the answers file yields no usable degradation pairs ({why})")
    return spec


def _build_scorer(args: argparse.Namespace, spec: str | None):
    """Build one scorer for the run and return it with the typed model, if any, and its label."""
    if spec is None:
        from dokimi.eval.judge import Judge
        from dokimi.eval.judge_validity import judge_scorer

        judge = Judge(model=args.judge_model, provider=args.judge_provider, temperature=args.judge_temperature)
        return judge_scorer(judge), None, f"{args.judge_provider}/{args.judge_model}"

    from dokimi.eval.typed_scorer import typed_scorer

    try:
        typed = typed_scorer(
            spec,
            max_len=args.typed_max_len,
            threads=args.typed_threads,
        )
    except ImportError as exc:  # a missing optional backend: a dependency, not an input
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(EXIT_USAGE)
    except (ValueError, OSError) as exc:  # a typed spec that cannot be used: an input refusal
        raise InputError(str(exc)) from exc
    # The budget is part of what was measured: one checkpoint at 512 and at
    # 2048 tokens is two arms.
    label = typed.name + (f" max_len={typed.effective_max_len}" if typed.effective_max_len else "")
    return typed, typed, label


def _context_store(args: argparse.Namespace):
    """The stored judge materials for ``--context stored`` (None otherwise); an InputError when the file has none."""
    if args.context != "stored":
        return None
    # The gate in the setting arms runs score in: each answer with its arm's
    # treatment material, from the artifact's judge_materials.
    from dokimi.eval.judge_context import JudgeContextStore

    # from_artifact reads the file's judge_materials, which the Run records do not keep.
    data = json.loads(Path(args.answers).read_text(encoding="utf-8"))
    store = JudgeContextStore.from_artifact(data) if isinstance(data, dict) else None
    if store is None or not any(store.materials().values()):
        raise InputError("--context stored needs an arms artifact with non-empty stored judge "
              "material; this file has none (judge_materials missing, or no record cites a "
              "digest that matches)")
    return store


def _warn_inconclusive(summary: dict, sequential: bool) -> None:
    if summary["inconclusive_variants"]:
        # --sequential ignores --bases, so pointing at it would send the user nowhere.
        more = "Raise --max-bases or add answers (see above)." if sequential else "Re-run with more --bases."
        print(
            "\n⚠️  INCONCLUSIVE at this sample size: "
            f"{', '.join(summary['inconclusive_variants'])}. {more}",
            file=sys.stderr,
        )
    if summary["unmeasured_variants"]:
        print(
            f"\n⚠️  INCONCLUSIVE: no pair was built for {', '.join(summary['unmeasured_variants'])} "
            "(the degradation left every answer unchanged).",
            file=sys.stderr,
        )


def _price_validity(args: argparse.Namespace, answers: list, variants: list[str], library: str,
                    run_meta: dict) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval judge validate`: True when the leaf stops here. Built before the
    judge exists. A sequential run stops each base early, so its estimate is the most it can make, not what it makes."""
    from dokimi.eval.judge_plan import validity_prompts

    if not (args.dry_run or args.max_usd is not None):
        return False
    if args.mode == "pairwise":
        raise InputError("--dry-run and --max-usd price the absolute judge; they do not price --mode pairwise")
    if args.scorer != "judge":  # a typed scorer reads the answer and makes no model call
        if args.dry_run:
            print(f"Plan: {args.scorer}, a typed scorer: 0 model calls. Dry run: nothing was written.")
        return args.dry_run
    n_bases = args.max_bases if args.sequential else args.bases
    from dokimi.eval.judge_sampling import check_judge_sampling
    from dokimi.eval.judge_validity import NoUsablePairs
    from dokimi.llm_providers import check_caller_provider

    check_judge_sampling(args.judge_provider, args.judge_model, args.judge_temperature, None)
    check_caller_provider(args.judge_provider)
    try:
        prompts = validity_prompts(answers, n_bases=n_bases, seed=args.seed, variants=variants, library=library,
                                   store=_context_store(args), base_flag="--max-bases" if args.sequential else "--bases")
    except NoUsablePairs as exc:  # the same refusal the run gives, before any judge
        raise InputError(str(exc)) from exc
    if args.dry_run:
        warn_recorded_self_judge(run_meta, _validity_judges(args), "eval judge validate")
    shape = (f"up to {n_bases} base answers x {len(variants)} variants, sequential (the most it can make)"
             if args.sequential else f"{n_bases} base answers x {len(variants)} variants")
    return stop_if_priced(prompts, args=args, label=f"eval judge validate, {args.judge_provider}/{args.judge_model}: "
                                                    f"{shape}, {len(prompts)} judge calls")


def _announce_validity(args: argparse.Namespace, label: str, variants: list[str]) -> None:
    """The header line of `eval judge validate`: the shape of the run, sequential or fixed."""
    if args.sequential:
        print(f"Judge validity check: {label}, sequential — up to {args.max_bases} base answers "
              f"x {len(variants)} variants, stopping each when decided")
    else:
        print(f"Judge validity check: {label}, {args.bases} base answers x {len(variants)} variants")


def cmd_eval_judge_validity(args: argparse.Namespace) -> None:
    """Measure whether the judge can order pairs whose ordering is known."""
    _judge_arg_problems(args)
    run = _load_answers(args.answers)
    answers = list(run.records)
    library = args.product or run.meta.get("library_name") or "the library"
    variants = _judge_variants(args)
    spec = _validate_scorer(args, answers, variants, library)
    if _price_validity(args, answers, variants, library, run.meta):
        return
    check_optional_output(args.output)  # exit 2 before the first judge call (docs/quickstart.md, "Exit codes")
    scorer, typed, label = _build_scorer(args, spec)
    store = _context_store(args)
    warn_recorded_self_judge(run.meta, _validity_judges(args), "eval judge validate")
    pair_scorer = None
    if args.mode == "pairwise":
        from dokimi.commands.judge_reliability import pairwise_judge

        pairwise, label = pairwise_judge(args)
        pair_scorer = pairwise.pair_scorer()
    _announce_validity(args, label, variants)

    def progress(done: int, total: int) -> None:
        if done % 10 == 0 or done == total:
            print(f"  [{done}/{total}]", flush=True)

    common = dict(
        judge=label, seed=args.seed, variants=variants, library=library,
        min_accuracy=args.min_accuracy, progress=progress,
        # One model is shared, and usage["seconds"] is summed over calls: on a pool it
        # overstates the cost per score by the pool size.
        concurrency=1 if typed is not None else args.concurrency,
        pair_scorer=pair_scorer,
        store=store,
    )
    from dokimi.eval.judge_validity import run_validity  # already loaded by _judge_arg_problems

    try:
        if args.sequential:
            from dokimi.eval.judge_sequential import run_sequential

            report = run_sequential(answers, scorer, max_bases=args.max_bases, **common)
        else:
            report = run_validity(answers, scorer, n_bases=args.bases, **common)
    except NoUsablePairs as exc:  # none long enough, all no-ops, none with material
        raise InputError(str(exc)) from exc

    # Written before anything is printed: a console that cannot encode the summary must not lose the run.
    if args.output:
        out = Path(args.output)
        result = {**report.to_dict(), "judge_temperature": args.judge_temperature}
        # Which answers the gate was measured on: a judge that passes on one
        # answer model's output is not thereby validated on another's.
        result["summary"]["answers_model"] = run.meta.get("model")
        if typed is not None:
            result["summary"]["typed_arm"] = typed.report_fields()
        save_artifact_or_exit("judge_validity", result, out, code=EXIT_USAGE)

    print()
    print(report.format_summary())
    if typed is not None:
        print(f"\n  arm cost: {typed.usage_summary()}")
    if args.output:
        print(f"\n✅ Validity report saved to {out}")

    summary = report.summary()
    if not summary["passed"]:
        sys.exit(EXIT_FAILURE)
    # A pass whose interval straddles the gate is inconclusive: it warns and exits 3 (§2.6), not 0.
    # --strict makes it a failure (exit 1).
    if not summary["conclusive"]:
        _warn_inconclusive(summary, args.sequential)
        sys.exit(EXIT_FAILURE if args.strict else EXIT_INCONCLUSIVE)


def register(sub, positive_int):
    """Add the `eval` subcommand group and its `score` and `judge` groups; return the eval subparsers.

    The groups that join `eval` (personas, questions, tasks, triggers, check) register on the return value.
    """
    # Eval subcommand group
    eval_p = sub.add_parser("eval", help="Build and check eval sets, score answers, calibrate judges")
    from dokimi.eval.judge_plan import add_plan_flags

    eval_sub = eval_p.add_subparsers(dest="eval_cmd", required=True)
    eval_coverage.register(eval_sub)
    eval_draft_evals.register(eval_sub)
    eval_graph.register(eval_sub)
    eval_install.register(eval_sub)

    score_group = eval_sub.add_parser(
        "score", help="Score answers: pointwise, pairwise, panel, checklist, grounding, ragas, reference")
    score_sub = score_group.add_subparsers(dest="score_cmd", required=True)

    # eval score pointwise
    score_p = score_sub.add_parser("pointwise", help="Score answers using LLM-as-judge")
    score_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    score_p.add_argument("--answers", required=True,
                         help="Answers JSON file, or a run (its directory, run_id or name) whose answers to read")
    add_run_flags(score_p, "eval.v1.json")
    cli_flags.add(score_p, "output", "--out", dest="output", default=None,
                  help="Write the eval.v1 file here and no run directory")
    add_model_flag(
        score_p, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    score_p.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY, help="Parallel judge calls (default: 5)")
    score_p.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                         help="Judge sampling temperature, recorded as judge_temperature in the output")
    score_p.add_argument("--judge-placeholder", action="store_true", dest="judge_placeholder",
                         help="Judge the no-retrieval placeholder answers too (default: they are not scored)")
    add_plan_flags(score_p)
    score_p.set_defaults(func=cmd_eval_score)

    # eval score ragas
    ragas_p = score_sub.add_parser("ragas", help="Run RAGAS meta-evaluation on answers")
    ragas_p.add_argument("--answers", required=True, help="Path to answers JSON file")
    ragas_p.add_argument("--ragas-model", default=DEFAULT_JUDGE_MODEL,
                         help=f"LLM for RAGAS judge (default: {DEFAULT_JUDGE_MODEL})")
    ragas_p.add_argument("--ragas-provider", default=DEFAULT_JUDGE_PROVIDER, choices=["openai", "anthropic"],
                         help=f"Provider for RAGAS judge LLM (default: {DEFAULT_JUDGE_PROVIDER})")
    ragas_p.set_defaults(func=cmd_eval_ragas)

    # eval score grounding (reference-free, no LLM)
    grounding_p = score_sub.add_parser(
        "grounding", help="Reference-free grounding/citation metrics with confidence intervals"
    )
    grounding_p.add_argument("--answers", required=True, help="Path to answers JSON file")
    cli_flags.add(grounding_p, "output", "--out", dest="output", default=None, help="Output JSON report path")
    grounding_p.add_argument("--threshold", type=float, default=0.5,
                             help="Grounding score above which an answer counts as grounded (default: 0.5)")
    grounding_p.set_defaults(func=cmd_eval_grounding)

    # eval judge validate (does the judge order known-worse answers below better ones?)
    judge_group = eval_sub.add_parser("judge", help="Judge calibration: validate, wording, agreement")
    judge_sub = judge_group.add_subparsers(dest="judge_cmd", required=True)
    validity_p = judge_sub.add_parser(
        "validate",
        help="Measure judge discriminative validity on deterministic degradations (exits 1 on FAIL)",
    )
    validity_p.add_argument("--answers", required=True, help="Path to answers JSON file")
    validity_p.add_argument("--product", default=None, help="Library name (default: read from answers file)")
    validity_p.add_argument("--bases", type=positive_int, default=20,
                            help="Number of base answers to degrade (default: 20)")
    validity_p.add_argument("--variants", default=None,
                            help="Comma-separated degradations (default: all)")
    validity_p.add_argument("--seed", type=int, default=0, help="Seed for the degradations (default: 0)")
    validity_p.add_argument("--min-accuracy", type=float, default=DEFAULT_MIN_ACCURACY, dest="min_accuracy",
                            help=f"Pairwise accuracy gate, per degradation (default: {DEFAULT_MIN_ACCURACY}); "
                                 "with --sequential it must lie in 0.03-0.97")
    validity_p.add_argument("--strict", action="store_true",
                            help="Also exit 1 when an above-threshold result is INCONCLUSIVE — its 95%% CI "
                                 "straddles the gate, so the run cannot tell it from a FAIL")
    validity_p.add_argument("--sequential", action="store_true",
                            help="Add bases in rounds and stop each degradation once an SPRT can call "
                                 "it PASS or FAIL (ignores --bases; see --max-bases)")
    validity_p.add_argument("--max-bases", type=positive_int, default=120, dest="max_bases",
                            help="Cap on base answers in --sequential mode (default: 120)")
    validity_p.add_argument("--context", choices=["none", "stored"], default="none",
                            help="What the judge sees with each answer: none (default), or 'stored' — "
                                 "the arm's treatment material from the artifact's judge_materials, the "
                                 "setting an arms run scores skill and docs arms in. Exits 2 with a typed "
                                 "scorer or --mode pairwise, with no verified material, when an arm "
                                 "loses all its bases, has only padding pairs or gets none sampled, when a --sequential run "
                                 "would pass with none of an arm's bases scored, or when no pair is usable")
    validity_p.add_argument("--mode", choices=["absolute", "pairwise"], default="absolute",
                            help="absolute: score each member 0-100 (the shipped judge); pairwise: show "
                                 "the judge both members, in both orders, and ask which is better")
    validity_p.add_argument("--escalate-model", default=None, dest="escalate_model",
                            help="With --mode pairwise: re-ask pairs the judge answered inconsistently across the two orders with this model")
    validity_p.add_argument("--escalate-provider", default=None, dest="escalate_provider", choices=JUDGE_PROVIDERS,
                            help="Provider for --escalate-model. Defaults to the judge provider when named. "
                                 "With the default provider, a bare Claude or GPT ID can select its direct API.")
    validity_p.add_argument("--escalate-ties", action="store_true", dest="escalate_ties",
                            help="Also escalate pairs called TIE in both orders (default: only order-inconsistent)")
    validity_p.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                            help=f"Parallel judge calls (default: {DEFAULT_CONCURRENCY})")
    add_model_flag(
        validity_p, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    validity_p.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                            help="Judge sampling temperature; match arms run --judge-temperature to certify the same judge")
    validity_p.add_argument("--scorer", default="judge",
                            help="Arm to grade: 'judge' (default, the shipped LLM judge) or "
                                 "'typed:<backend>[:<repo>]' for a local typed-decision "
                                 "baseline arm — needs the [typed-scorer] extra")
    validity_p.add_argument("--typed-max-len", type=non_negative_int, default=0, dest="typed_max_len",
                            help="Token budget for a typed arm's state (default: the "
                                 "checkpoint's own, 512 for laya English — answers are "
                                 "longer than that and get truncated)")
    validity_p.add_argument("--typed-threads", type=positive_int, default=None, dest="typed_threads",
                            help="CPU threads for a typed arm (default: torch's own)")
    cli_flags.add(validity_p, "output", "--out", dest="output", default=None, help="Output JSON report path")
    add_plan_flags(validity_p)
    validity_p.set_defaults(func=cmd_eval_judge_validity)

    from dokimi.commands import judge_reliability

    judge_reliability.register(score_sub, judge_sub, positive_int)  # eval score checklist and pairwise; eval judge wording and agreement

    from dokimi.commands import answer_formats

    answer_formats.register_eval(score_sub, eval_sub, positive_int)  # eval score reference; eval native-import

    from dokimi.commands import headroom

    headroom.register_eval(eval_sub, positive_int)  # eval headroom

    from dokimi.commands import redteam

    redteam.register_eval(eval_sub)  # eval redteam

    from dokimi.commands import skill_coverage

    skill_coverage.register_eval(eval_sub)  # eval skill-coverage
    from dokimi.commands import leak

    leak.register_eval(eval_sub)  # eval leak

    # eval score panel
    panel_p = score_sub.add_parser("panel", help="Score answers using a multi-judge panel")
    panel_p.add_argument("--answers", required=True, help="Path to answers JSON file")
    panel_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    cli_flags.add(panel_p, "output", "--out", dest="output", default=None, help="Output file (default: eval/{product}_panel.json)")
    add_model_flag(
        panel_p, "--model", dest="model", provider_dest="provider",
        providers=ANSWER_PROVIDERS, default_model=DEFAULT_JUDGE_MODEL, default_provider=DEFAULT_JUDGE_PROVIDER,
        help="Default LLM model for all judges",
    )
    panel_p.add_argument("--roles", default=None,
                         help="Comma-separated judge roles (default: technical_expert,developer_advocate,doc_reviewer)")
    panel_p.add_argument(
        "--judge-configs", default=None, dest="judge_configs",
        help=(
            "Per-role model config (overrides --model/--roles). "
            "Format: 'role:model:provider,...' "
            "e.g. 'technical_expert:claude-sonnet-5-5:anthropic,"
            "developer_advocate:claude-opus-5-5:anthropic,"
            "doc_reviewer:gemini-2.0-flash:google'"
        ),
    )
    panel_p.add_argument("--concurrency", type=positive_int, default=6,
                         help="Parallel judge API calls (default: 6)")
    panel_p.add_argument("--limit", type=positive_int, default=None,
                         help="Evaluate only first N answers (useful for testing)")
    panel_p.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                         help="Sampling temperature for every panel judge, recorded as judge_temperature")
    panel_p.set_defaults(func=cmd_eval_panel_score)

    return eval_sub
