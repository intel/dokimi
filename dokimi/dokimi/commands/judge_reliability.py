# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""eval score checklist / eval judge wording: the judge-reliability checks beyond judge-validity."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Sequence

from dokimi import cli_flags
from dokimi.cli_model_ref import add_model_flag
from dokimi.defaults import (
    DEFAULT_CONCURRENCY,
    DEFAULT_JUDGE_PROVIDER,
    JUDGE_MODEL_FOR_PROVIDER,
    JUDGE_MODEL_HELP,
)
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.eval.judge_validity import DEFAULT_MIN_ACCURACY
from dokimi.files import InputError, read_json_input
from dokimi.model_names import warn_recorded_self_judge
from dokimi.commands._output import check_artifact_output, check_optional_output, save_artifact_or_exit, write_text_or_exit
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_INVALID, EXIT_USAGE
from dokimi.commands._shared import pairwise_judges, stop_if_priced, stop_if_priced_plans
from dokimi.commands.score_rundir import CallRejected, PathOf, add_run_flags, refuse_run_flags, save_report, score_into, task_of

if TYPE_CHECKING:
    from dokimi.commands.score_rundir import ScoreRun
    from dokimi.eval.cross_judge import CrossJudgeReport, Measure
    from dokimi.eval.judge_context import JudgeContextStore


def _read_json(path: str):
    """The parsed JSON at ``path``; an InputError naming the file when it cannot be read (exit 2)."""
    return read_json_input(path)


def _load_json_object(path: str, key: str, kind: type = dict) -> dict:
    """The JSON object at ``path``, or InputError naming the file.

    The object must also hold a ``kind`` (object or list) under ``key``.
    """
    data = _read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get(key), kind):
        what = f"a JSON object with a `{key}` {'list' if kind is list else 'object'}"
        raise InputError(f"{path} is not {what}")
    return data


def _judge_name(doc: dict, path: str) -> str:
    summary = doc.get("summary")
    judge = summary.get("judge") if isinstance(summary, dict) else None
    return judge if isinstance(judge, str) and judge else Path(path).stem


def _result_measure(path: str, key: str, kind: type, build):
    """The measure an `eval score pairwise` or `eval score checklist` file gives, or an InputError naming the file.

    *build* is ``(doc, name) -> Measure``; it raises ValueError on an entry of the wrong shape.
    """
    doc = _load_json_object(path, key, kind)
    try:
        return build(doc, _judge_name(doc, path))
    except ValueError as exc:
        raise InputError(f"{path}: {exc}") from exc


def _load_answers(path: str):
    """The parsed file and its answers records (dokimi/records.py); a RecordError (an InputError) if not."""
    from dokimi.records import read

    data = _read_json(path)
    return data, list(read(data, source=path, section="answers").records)


def _load_points(path: str):
    """(question_id -> required points, ask question ids) from a questions file, or an InputError naming it."""
    from dokimi.eval.checklist import load_points_and_asks

    try:
        return load_points_and_asks(path)
    except (OSError, ValueError) as exc:  # ValueError covers bad JSON, bad UTF-8 and a refused set
        raise InputError(f"cannot read questions {path}: {exc}") from exc


def _require_arms(path: str, records, command: str) -> None:
    """Exit 2, before any judge call, when no answers record holds ``arms``.

    The arm judges read an arms run; a binary answers file's ``with_docs`` and
    ``without_docs`` are not arms to them, so such a file would judge nothing.
    """
    from dokimi.records import has_arms

    if not has_arms(records):
        raise InputError(f"{path} has no arms answers (no record has an `arms` field); "
                         f"eval {command} reads an arms run (arms run --out), not a binary "
                         "with_docs/without_docs answers file")


def _progress(label: str = ""):
    def cb(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            print(f"  {label}[{done}/{total}]", flush=True)
    return cb


def _check_judge_temperature(judges: list[tuple[str, str]], temperature, *, probe: bool = True) -> None:
    """Refuse before any judgement when a (model, provider) judge rejects ``temperature``.

    The provider table naming the setting unsupported is an input refusal: exit 2, no call made.
    A probe call the judge rejects is a failed model call: exit 1, the same code ``arms run`` gives.
    """
    if temperature is None:
        return
    from dokimi.eval.arms_run import ProbeError, probe_sampling
    from dokimi.llm import sampling_refusals
    from dokimi.llm_sampling import refusal_clause

    for model, provider in dict.fromkeys(judges):
        if refused := sampling_refusals(model, provider, temperature=temperature):
            raise InputError(f"--judge-temperature {temperature} is rejected by judge {provider}/{model}: "
                             f"provider '{provider}' does not support {refusal_clause(refused)} for model '{model}'")
        if not probe:
            continue
        try:
            probe_sampling(model, provider, temperature, None)
        except ProbeError as exc:
            said = f"--judge-temperature {temperature} is rejected by judge {provider}/{model}: {exc}"
            print(f"Error: {said}", file=sys.stderr)
            raise CallRejected(said) from exc  # exit 1; in a scoring run the cell says why
        except ValueError as exc:  # refused by litellm's provider table before any request
            raise InputError(f"--judge-temperature {temperature} is rejected by judge {provider}/{model}: {exc}") from exc


def pairwise_judge(args: argparse.Namespace):
    """A both-order pairwise judge from --judge-* and optional --escalate-* args; returns (judge, label)."""
    from dokimi.eval.judge import Judge
    from dokimi.eval.pairwise import PairwiseJudge

    temperature = getattr(args, "judge_temperature", None)

    def asker(model: str, provider: str):
        llm = Judge(model=model, provider=provider, temperature=temperature).llm
        return lambda prompt, draw=0, cache_if=None: llm.invoke(prompt, draw=draw, cache_if=cache_if).content

    label = f"{args.judge_provider}/{args.judge_model} pairwise"
    judges = pairwise_judges(args)
    escalate = None
    if len(judges) > 1:
        label += f" → {judges[1][1]}/{judges[1][0]}"
    _check_judge_temperature(judges, temperature)
    if len(judges) > 1:
        escalate = asker(*judges[1])
    judge = PairwiseJudge(ask=asker(args.judge_model, args.judge_provider), escalate=escalate,
                          escalate_ties=bool(getattr(args, "escalate_ties", False)))
    return judge, label


def _price_pairwise(args: argparse.Namespace, records, library: str, baseline: str, arms) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval score pairwise`: True when the leaf stops here. Priced before any
    judge is built. The escalation judge is priced for every pair: an upper bound, since only the undecided pairs
    are sent to it, so a cap can refuse a run that would have cost less. A --judge-temperature the provider table
    rejects is refused first, priced or not: no call, no run directory (the sampling probe runs in the run)."""
    judges = pairwise_judges(args)  # (model, provider): the judge, then the escalation judge when one is named
    temperature = getattr(args, "judge_temperature", None)
    _check_judge_temperature(judges, temperature, probe=False)
    if not (args.dry_run or args.max_usd is not None):
        return False
    from dokimi.eval.judge_plan import pairwise_prompts

    prompts = pairwise_prompts(records, library=library, baseline_arm=baseline, arms=arms)
    sampling_probe = temperature is not None
    plans = [(model, provider, prompts, sampling_probe) for model, provider in judges]
    names = " → ".join(f"{provider}/{model}" for model, provider in judges)
    note = "; escalation priced for every pair, an upper bound" if len(judges) > 1 else ""
    label = f"eval score pairwise, {names}: {len(prompts)} judge call(s), both orders of every pair{note}"
    return stop_if_priced_plans(plans, label=label, args=args)


def cmd_eval_pairwise(args: argparse.Namespace) -> None:
    """Every arm against the baseline, both answers shown together, both orders; in a run directory without --out."""
    from dokimi.eval.pairwise import pairwise_jobs, run_arm_pairwise

    refuse_run_flags(args, "pairwise")
    data, records = _load_answers(args.answers)
    baseline = args.baseline_arm or (data.get("baseline_arm") if isinstance(data, dict) else None) or "baseline"
    library = args.product or (data.get("library_name") if isinstance(data, dict) else None) or "the library"
    arms = [a.strip() for a in args.arms.split(",")] if args.arms else None
    _require_arms(args.answers, records, "eval score pairwise")
    jobs = pairwise_jobs(records, baseline_arm=baseline, arms=arms)  # refuse a blank question before the probe call
    warn_recorded_self_judge(data, pairwise_judges(args), "eval score pairwise")
    if not jobs:  # before the probe call and the run directory, as the in-run check below would after them
        raise InputError(f"no question has both a `{baseline}` answer and another arm's")
    if _price_pairwise(args, records, library, baseline, arms):
        return
    if args.output:  # exit 2 before the first judge call (docs/quickstart.md, "Exit codes"): the JSON and the Markdown beside it
        check_artifact_output(args.output, keep_parents=False)
        check_artifact_output(str(Path(args.output).with_suffix(".md")), replace_read_only=False, keep_parents=False)

    def compare(path_of: PathOf, scoring: ScoreRun | None) -> None:
        judge, label = pairwise_judge(args)  # the sampling probe, a paid call: in the run
        print(f"Pairwise comparison: {label}, {len(records)} questions, baseline `{baseline}`")
        report = run_arm_pairwise(records, judge, label=label, library=library, baseline_arm=baseline, arms=arms,
                                  concurrency=args.concurrency, progress=_progress())
        if not report.verdicts and not report.errors:
            raise InputError(f"no question has both a `{baseline}` answer and another arm's")
        out = path_of("pairwise")
        md = save_report("pairwise", {**report.to_dict(), "judge_temperature": getattr(args, "judge_temperature", None)},
                         report.format_markdown, out, scoring, len(report.verdicts),
                         f"{len(report.verdicts)} arms with verdicts, {len(report.errors)} comparisons failed")
        if not report.verdicts:
            # Written first, so the reasons are not lost with the run.
            print(f"Error: all {len(report.errors)} comparison(s) failed; see `errors` in {out}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)  # a run failure, not bad input
        print()
        print(md)
        print(f"✅ Pairwise report saved to {out} (+ .md)")

    score_into(args, compare, leaf="pairwise", judge=f"{args.judge_provider}/{args.judge_model}",
               task=task_of(data, args.product, args.answers), inputs=[("--answers", args.answers)],
               settings=("judge_temperature", "baseline_arm", "arms", "escalate_model", "escalate_provider",
                         "escalate_ties"))


def _price_checklist(args: argparse.Namespace, records, points, arms, asks) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval score checklist`: True when the leaf stops here. Priced before the
    judge is built and before the sampling probe, which is a paid call too; the prompts are the run's own. A
    --judge-temperature the provider table rejects is refused first, priced or not: no call, no run directory."""
    _check_judge_temperature([(args.judge_model, args.judge_provider)], args.judge_temperature, probe=False)
    if not (args.dry_run or args.max_usd is not None):
        return False
    from dokimi.eval.judge_plan import checklist_prompts

    prompts = checklist_prompts(records, points, arms=arms, asks=asks)
    label = (f"eval score checklist, {args.judge_provider}/{args.judge_model}: {len(prompts)} judge call(s), "
             "both polarities of every expected point")
    return stop_if_priced(prompts, args=args, label=label,
                          sampling_probe=args.judge_temperature is not None)


def cmd_eval_checklist(args: argparse.Namespace) -> None:
    """Required-point coverage of every arm, against the questions' expected_topics; in a run directory without --out."""
    from dokimi.eval.checklist import checklist_jobs, run_checklist
    from dokimi.eval.judge import Judge

    refuse_run_flags(args, "checklist")
    data, records = _load_answers(args.answers)
    points, asks = _load_points(args.questions)
    baseline = args.baseline_arm or (data.get("baseline_arm") if isinstance(data, dict) else None) or "baseline"
    arms = [a.strip() for a in args.arms.split(",")] if args.arms else None
    _require_arms(args.answers, records, "eval score checklist")
    jobs = checklist_jobs(records, points, arms=arms, asks=asks)  # refuse a blank question before the probe call
    warn_recorded_self_judge(data, [(args.judge_model, args.judge_provider)], "eval score checklist")
    if not jobs:  # before the probe call and the run directory, as the in-run check below would after them
        raise InputError("no question in the answers file has expected_topics in --questions")
    if _price_checklist(args, records, points, arms, asks):
        return
    if args.output:  # exit 2 before the first judge call (docs/quickstart.md, "Exit codes"): the JSON and the Markdown beside it
        check_artifact_output(args.output, keep_parents=False)
        check_artifact_output(str(Path(args.output).with_suffix(".md")), replace_read_only=False, keep_parents=False)
    label = f"{args.judge_provider}/{args.judge_model}"
    print(f"Required-point coverage: {label}, {len(records)} questions, baseline `{baseline}`")

    def check(path_of: PathOf, scoring: ScoreRun | None) -> None:
        _check_judge_temperature([(args.judge_model, args.judge_provider)], args.judge_temperature)  # paid: in the run
        llm = Judge(model=args.judge_model, provider=args.judge_provider, temperature=args.judge_temperature).llm
        report = run_checklist(
            records, points,
            lambda prompt, draw=0, cache_if=None: llm.invoke(prompt, draw=draw, cache_if=cache_if).content,
            judge=label,
            baseline_arm=baseline, arms=arms, concurrency=args.concurrency, progress=_progress(), asks=asks,
        )
        if not report.verdicts:
            raise InputError("no question in the answers file has expected_topics in --questions")
        out = path_of("checklist")
        # an arm answer with no point the judge scored has no coverage, so it is not in n
        scored = sum(row["n"] for row in report.summary()["arms"].values())
        md = save_report("checklist", {**report.to_dict(), "judge_temperature": args.judge_temperature},
                         report.format_markdown, out, scoring, scored,
                         f"{scored} arm answers scored over {len(report.verdicts)} questions")
        print()
        print(md)
        print(f"✅ Coverage report saved to {out} (+ .md)")

    score_into(args, check, leaf="checklist", judge=label, task=task_of(data, None, args.answers),
               inputs=[("--answers", args.answers), ("--questions", args.questions)],
               settings=("judge_temperature", "baseline_arm", "arms"))


def _price_wording(args: argparse.Namespace, answers: list, library: str, variants: list[str], wordings: list[str],
                   n_pairs: int, label: str) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval judge wording`: True when the leaf stops here. Priced before any
    judge is built (its constructor builds a model client)."""
    if not (args.dry_run or args.max_usd is not None):
        return False
    from dokimi.eval.judge_plan import wording_prompts

    prompts, n_conditions = wording_prompts(answers, n_bases=args.bases, seed=args.seed, variants=variants,
                                            library=library, redraws=args.redraws, wordings=wordings)
    sampling_probe = args.judge_temperature is not None
    return stop_if_priced(prompts, args=args, label=f"eval judge wording, {label}: {n_pairs} pairs x "
                                                  f"{n_conditions} conditions, {len(prompts) + sampling_probe} judge calls",
                          sampling_probe=sampling_probe)


def _check_wording_names(wordings: list[str], variants: list[str]) -> None:
    """InputError for a wording or a degradation name that is not known."""
    from dokimi.eval.degrade import DEGRADATIONS
    from dokimi.eval.judge_wording import WORDINGS

    unknown = sorted(set(wordings) - set(WORDINGS))
    if unknown:
        raise InputError(f"unknown wording(s): {unknown}; known: {sorted(WORDINGS)}")
    unknown = sorted(set(variants) - set(DEGRADATIONS))
    if unknown:
        raise InputError(f"unknown degradation(s): {unknown}; known: {sorted(DEGRADATIONS)}")


def cmd_eval_judge_wording(args: argparse.Namespace) -> None:
    """Judge-validity under meaning-preserving rewrites of the judge prompt."""
    from dokimi.eval.degrade import DEGRADATIONS
    from dokimi.eval.judge import JUDGE_PROMPT, Judge
    from dokimi.eval.judge_validity import NoUsablePairs, build_validity_pairs, judge_scorer
    from dokimi.eval.judge_wording import WORDINGS, run_wording

    data, answers = _load_answers(args.answers)
    library = args.product or (data.get("library_name") if isinstance(data, dict) else None) or "the library"
    variants = [v.strip() for v in args.variants.split(",")] if args.variants else list(DEGRADATIONS)
    wordings = [w.strip() for w in args.wordings.split(",")] if args.wordings else list(WORDINGS)
    _check_wording_names(wordings, variants)
    judges = [(args.judge_model, args.judge_provider)]
    _check_judge_temperature(judges, args.judge_temperature, probe=False)
    warn_recorded_self_judge(data, judges, "eval judge wording")
    try:
        pairs = build_validity_pairs(answers, {}, n_bases=args.bases, seed=args.seed, variants=variants,
                                     library=library).pairs
    except NoUsablePairs as exc:  # the refusal `eval judge validate` gives, before any judge
        raise InputError(f"{args.answers}: {exc}") from exc
    label = f"{args.judge_provider}/{args.judge_model}"
    redraws = max(0, args.redraws)
    n_cond = 1 + redraws + len(wordings)
    print(f"Judge wording sensitivity: {label}, {len(pairs)} pairs x {n_cond} conditions "
          f"(original, {redraws} re-draw(s), {', '.join(wordings)})")
    if _price_wording(args, answers, library, variants, wordings, len(pairs), label):
        return
    check_optional_output(args.output)  # exit 2 before the first judge call (docs/quickstart.md, "Exit codes")
    _check_judge_temperature(judges, args.judge_temperature)

    def scorer_for(template, draw):
        return judge_scorer(Judge(model=args.judge_model, provider=args.judge_provider,
                                  temperature=args.judge_temperature, prompt_template=template), draw=draw)

    def progress(cond: str, done: int, total: int) -> None:
        if done == total:
            print(f"  {cond}: {total} pairs", flush=True)

    report = run_wording(
        pairs, scorer_for, JUDGE_PROMPT, judge=label, wordings=wordings, redraws=args.redraws,
        min_accuracy=args.min_accuracy, seed=args.seed, concurrency=args.concurrency, progress=progress,
    )
    if args.output:
        out = Path(args.output)
        save_artifact_or_exit("judge_wording", {**report.to_dict(), "judge_temperature": args.judge_temperature}, out,
                              code=EXIT_USAGE)
    print()
    print(report.format_summary())
    if args.output:
        print(f"\n✅ Wording report saved to {out}")
    summary = report.summary()
    if args.strict and not summary["measured"]:
        print(f"✗ incomplete: no pair scored under {', '.join(summary['unmeasured_conditions']) or 'any condition'} "
              f"({len(pairs)} pairs, errors per condition: {summary['n_errors']})", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    if args.strict and summary["fragile_variants"]:
        sys.exit(EXIT_FAILURE)


def _grounded_truth(args: argparse.Namespace) -> dict[str, str] | None:
    """question_id -> ground truth from --questions' expected_topics, for --grounded; None without it."""
    from dokimi.eval.question_text import ground_truth_from_topics

    if not args.grounded:
        return None
    if not args.questions:
        raise InputError("--grounded needs --questions (their expected_topics are the ground truth)")
    return {q: t for q, pts in _load_points(args.questions)[0].items()
            if (t := ground_truth_from_topics({"expected_topics": pts}))}


def _scorer_of(judge):
    def score(library, question, answer, ground_truth, context):
        return judge.score_answer(library_name=library, question=question, answer=answer,
                                  context=context, ground_truth=ground_truth)["aggregate"]
    return score


def _rescored_stored_scores(data: dict, baseline: str):
    """Yield ``(question_id, arm, score)`` for each stored score that a re-scored judge would read again.

    The arm exempt from the check is the one whose recorded kind is baseline, as in
    unreproducible_arms: --baseline-arm only picks the comparison's reference arm.
    """
    from dokimi.eval.judge_context import SOURCE_STORED
    from dokimi.records import ASK, outcome_of

    kinds = {arm: (body.get("metadata") or {}).get("arm_kind")
             for r in data.get("answers") or []
             if isinstance(r, dict) and isinstance(r.get("arms"), dict)
             for arm, body in r["arms"].items() if isinstance(body, dict)}
    for ev in data.get("evaluations") or []:
        if not isinstance(ev, dict) or outcome_of(ev) == ASK:
            continue
        qid = ev.get("question_id")
        for arm, s in (ev.get("scores") or {}).items():
            kind = kinds.get(arm) or ("baseline" if arm == baseline else None)
            if isinstance(s, dict) and s.get("judge_context_source") == SOURCE_STORED and kind != "baseline":
                yield qid, arm, s


def _digest_gaps(data: dict, baseline: str, materials) -> tuple[dict[str, list], dict[str, list]]:
    """Per arm, the questions where a re-scored judge would read a different text than the stored judge
    (``differs``), or none it can read at all (``unserved``). Only questions with an answer record count."""
    from dokimi.records import question_id

    answered = {question_id(r) for r in data.get("answers") or []
                if isinstance(r, dict) and isinstance(question_id(r), (str, int))}
    differs: dict[str, list] = {}
    unserved: dict[str, list] = {}
    for qid, arm, score in _rescored_stored_scores(data, baseline):
        if not isinstance(qid, (str, int)):
            unserved.setdefault(arm, []).append(qid)  # no usable id: the reader uses snippets
        elif qid not in answered:
            continue
        elif (served := materials.digest_of(qid, arm)) is None:
            unserved.setdefault(arm, []).append(qid)
        elif score.get("judge_context_sha256") != served:
            differs.setdefault(arm, []).append(qid)
    return differs, unserved


def _cross_judge_problems(args: argparse.Namespace, data: dict, baseline: str,
                          materials: Optional[JudgeContextStore]) -> list[str]:
    """Why the stored scores cannot be compared with the re-scored judges, one line per reason; [] when they can.

    Called only when the file holds stored scores. Re-scored judges get the file's judge_materials;
    pairwise and checklist judges see the answers alone, so each path sees a different input.
    """
    from dokimi.eval.cross_judge import unreproducible_arms
    from dokimi.eval.judge_context import JUDGE_CONTEXT_BASELINE

    unrepro: set[str] = set()
    differs: dict[str, list] = {}
    unserved: dict[str, list] = {}
    if args.pairwise or args.checklist:
        unrepro.update(unreproducible_arms(data))
    elif materials is not None and materials.mode != JUDGE_CONTEXT_BASELINE:
        # The --judge gate: each stored score's digest against what the reader serves for it.
        differs, unserved = _digest_gaps(data, baseline, materials)
    problems: list[str] = []
    if unrepro:
        problems.append(f"the stored judge saw treatment material for {', '.join(sorted(unrepro))}, but a "
                        "pairwise or checklist judge sees only the answers, not the arm's treatment material, "
                        "so the comparison would mix a change of judge with a change of input. Pass "
                        "--no-stored to compare them with each other.")
    for arm, qids in sorted(differs.items()):
        problems.append(f"for {arm}, the stored score cites different material than the arm record "
                        f"serves a re-scored judge, for question(s) {', '.join(map(repr, qids))}: the "
                        "re-scored judge would read a different text. Pass --no-stored to compare "
                        "them with each other.")
    for arm, qids in sorted(unserved.items()):
        problems.append(f"for {arm}, no usable material can be read for question(s) "
                        f"{', '.join(map(repr, qids))} (the record cites no digest, the text fails its "
                        "digest, or the question has no usable id), so a re-scored judge would read "
                        "snippets where the stored judge read the material. Pass --no-stored to "
                        "compare them with each other.")
    return problems


def _load_pairs(args: argparse.Namespace, baseline: str) -> list[Measure]:
    """The measures of the `eval score pairwise` and `eval score checklist` files, read before any judge call."""
    from dokimi.eval.cross_judge import coverage_measure, pairwise_measure

    from_files = [_result_measure(p, "verdicts", dict, lambda doc, name: pairwise_measure(doc, name, baseline))
                  for p in args.pairwise or []]
    from_files += [_result_measure(p, "questions", list, coverage_measure) for p in args.checklist or []]
    return from_files


def _load_validity(args: argparse.Namespace) -> list[dict]:
    """The summaries of the `eval judge validate` files, read before any judge call."""
    return [_load_json_object(v, "summary")["summary"] for v in args.validity or []]


def _agreement_judge_specs(args: argparse.Namespace, records, *, probe: bool = True, notes: bool = True):
    """Validate judges on the CLI and report which questions are outside agreement. ``probe=False`` makes no
    sampling probe call, for a plan (--dry-run, --max-usd); ``notes=False`` leaves out the skip notice, which the
    run prints itself (a plan on the way to a real run would print it twice)."""
    from dokimi.eval.cross_judge import scored_answers
    from dokimi.records import ASK

    specs = [j.strip() for raw in (args.judges or []) for j in raw.split(",") if j.strip()]
    if not specs:
        return []
    _require_arms(args.answers, records, "eval judge agreement --judge")
    jobs = scored_answers(records)  # refuse a blank question before the probe call
    ask_count = sum(row.expected_outcome == ASK for row in records)
    if ask_count and notes:
        noun = "question" if ask_count == 1 else "questions"
        print(f"Skipped {ask_count} ask {noun} in judge agreement (own rubric).", file=sys.stderr)
    _check_judge_temperature([(m, p) for p, _, m in (s.partition("/") for s in specs) if m and p in JUDGE_PROVIDERS],
                             args.judge_temperature, probe=probe and bool(jobs or not ask_count))
    validated = []
    for spec in dict.fromkeys(specs):
        provider, _, model = spec.partition("/")
        if not model or provider not in JUDGE_PROVIDERS:
            raise InputError(f"--judge entry '{spec}' must be provider/model, provider in {JUDGE_PROVIDERS}")
        if jobs or not ask_count:
            validated.append((spec, provider, model))
    return validated


def _score_judges(args: argparse.Namespace, data, records, report, *, library: str,
                  truth: Optional[dict[str, str]], materials: Optional[JudgeContextStore]) -> None:
    """Re-score the arms under each --judge judge, one measure per judge (and per grounding)."""
    from dokimi.eval.cross_judge import score_measure
    from dokimi.eval.judge import Judge

    for spec, provider, model in _agreement_judge_specs(args, records):
        warn_recorded_self_judge(data, [(model, provider)], "eval judge agreement")
        print(f"Scoring with {spec} ...", flush=True)
        judge = Judge(model=model, provider=provider, temperature=args.judge_temperature)
        for grounding in ([None, truth] if truth and args.both else [truth]):
            report.measures.append(score_measure(
                records, _scorer_of(judge), name=f"{provider}/{model}", library=library,
                concurrency=args.concurrency, progress=_progress(), ground_truth=grounding,
                store=materials,
            ))


NOTHING_TO_COMPARE = "nothing to compare — give --judge, --checklist, or an answers file with evaluations"


def _price_agreement(args: argparse.Namespace, data, records, library: str, truth: Optional[dict[str, str]],
                     materials: Optional[JudgeContextStore], *, compared: bool) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval judge agreement`: True when the leaf stops here. Built before any
    Judge, whose constructor builds a model client: the prompts come from the arms file and the file's judge
    materials, the sampling probe is counted, not made. Only --judge makes paid calls. ``compared``: a stored or
    file measure exists; without it and without a judge the plan refuses what the run refuses."""
    from dokimi.eval.judge_plan import agreement_prompts

    specs = _agreement_judge_specs(args, records, probe=False, notes=args.dry_run)
    if not specs:
        if not compared:
            raise InputError(NOTHING_TO_COMPARE)
        reason = "no question for a judge to score" if args.judges else "no --judge"
        return stop_if_priced_plans([], label=f"eval judge agreement: {reason}, so no model call", args=args)
    groundings = [None, truth] if truth and args.both else [truth]
    # The prompt of an answer does not depend on the judge: one list, priced once for each judge.
    prompts = agreement_prompts(records, library=library, groundings=groundings, store=materials)
    if args.dry_run:
        for _, provider, model in specs:
            warn_recorded_self_judge(data, [(model, provider)], "eval judge agreement")
    names = ", ".join(f"{p}/{m}" for _, p, m in specs)
    label = f"eval judge agreement, {len(specs)} judge(s) ({names}) x {len(groundings)} grounding pass(es)"
    plans = [(model, provider, prompts, args.judge_temperature is not None) for _, provider, model in specs]
    return stop_if_priced_plans(plans, label=label, args=args)


def _warn_validity(report: CrossJudgeReport, validity: list[dict], data) -> None:
    """Apply the --validity gates to the measures; stderr for a gate measured on other answers or matching nothing."""
    answers_model = data.get("model") if isinstance(data, dict) else None
    for v in validity:
        if v.get("answers_model") and answers_model and v["answers_model"] != answers_model:
            print(f"⚠️  --validity for `{v.get('judge')}` was measured on {v['answers_model']} answers, "
                  f"these are {answers_model}'s — the gate may not transfer", file=sys.stderr)
    for missed in report.apply_validity(validity):
        print(f"⚠️  --validity for `{missed}` matches no measure (compare the judge labels and contexts)", file=sys.stderr)


def _print_agreement(report: CrossJudgeReport, out: Path, judge_temperature) -> None:
    """Save the JSON report (first: the paid calls are in it) and the Markdown beside it, then print the Markdown."""
    md = report.format_markdown()
    save_artifact_or_exit("cross_judge", {**report.to_dict(), "judge_temperature": judge_temperature}, out,
                          code=EXIT_USAGE)
    write_text_or_exit(out.with_suffix(".md"), md, code=EXIT_USAGE)
    print()
    print(md)
    print(f"✅ Cross-judge report saved to {out} (+ .md)")


def cmd_eval_cross_judge(args: argparse.Namespace) -> None:
    """Score the same arms under several judges and label each arm's verdict."""
    from dokimi.eval.cross_judge import CrossJudgeReport, stored_measure
    from dokimi.eval.judge_context import JudgeContextStore

    # A RecordError here is an InputError: cli.main prints it and exits 2 (bad input, not a failed gate).
    data, records = _load_answers(args.answers)
    truth = _grounded_truth(args)
    baseline = args.baseline_arm or (data.get("baseline_arm") if isinstance(data, dict) else None) or "baseline"
    library = args.product or (data.get("library_name") if isinstance(data, dict) else None) or "the library"
    report = CrossJudgeReport(baseline_arm=baseline, require_validated=args.require_validated)
    # What the arms run's judge saw, when the file keeps it (judge_materials). Built
    # once and only for --judge: it is the store the gate checks and the judge reads.
    materials: Optional[JudgeContextStore] = (
        JudgeContextStore.from_artifact(data) if args.judges and isinstance(data, dict) else None
    )
    stored = None if args.no_stored or not isinstance(data, dict) else stored_measure(data)
    if (m := stored):
        # The comparison is refused, not mixed, when the stored judge's input differs from the re-scored one.
        problems = _cross_judge_problems(args, data, baseline, materials)
        if problems:
            raise InputError("\n".join(problems))
        report.measures.append(m)

    # Read every result file, and its entries, before the first judge call, so a bad file costs no paid calls.
    from_files = _load_pairs(args, baseline)
    validity = _load_validity(args)
    if args.dry_run or args.max_usd is not None:
        if _price_agreement(args, data, records, library, truth, materials,
                            compared=bool(report.measures or from_files)):
            return
    _score_judges(args, data, records, report, library=library, truth=truth, materials=materials)
    report.measures += from_files
    _warn_validity(report, validity, data)
    if not report.measures:
        raise InputError(NOTHING_TO_COMPARE)
    out = Path(args.output or Path(args.answers).with_name(Path(args.answers).stem + "_crossjudge.json"))
    _print_agreement(report, out, args.judge_temperature)
    _scored_nothing_exit(report.unscored())
    if args.strict:
        _strict_cross_judge_exit(report.summary()["arms"], report.baseline_arm)


def _scored_nothing_exit(unscored: Sequence[Measure]) -> None:
    """Exit 1 (a run failure) when a ``--judge`` judge scored none of its answers.

    That is a judge that could not run (no key, an unknown model, a dead endpoint),
    not a measurement, so it fails the run even without ``--strict`` and even when
    other measures still label every arm. A judge that scored some answers only warns.
    """
    dead = [m for m in unscored if m.unscored == m.asked]
    for m in dead:
        print(f"Error: {m.name} ({m.kind}) scored none of its {m.asked} answers, first error: {m.first_error}",
              file=sys.stderr)
    if dead:
        sys.exit(EXIT_FAILURE)


def _strict_cross_judge_exit(arms: dict[str, dict[str, Any]], baseline_arm: str) -> None:
    """Exit 4 (invalid) when an arm is JUDGE-DEPENDENT, else 3 (inconclusive) when no arm was compared or an arm is
    NOT MEASURED (issue #94 §2.6). Both lines print before the exit, so stderr names every arm the verdict counts."""
    dependent = sorted(a for a, r in arms.items() if r["label"] == "JUDGE-DEPENDENT")
    if dependent:
        print(f"✗ judge-dependent against `{baseline_arm}`: {', '.join(dependent)}", file=sys.stderr)
    unmeasured = sorted(a for a, r in arms.items() if r["label"] == "NOT MEASURED")
    inconclusive = not arms or bool(unmeasured)
    if inconclusive:
        why = f"{len(unmeasured)} of {len(arms)} arm(s) NOT MEASURED: {', '.join(unmeasured)}" if arms else \
            "no arm has a scored question to compare"
        print(f"✗ incomplete against `{baseline_arm}`: {why}", file=sys.stderr)
    if dependent:  # invalid (4) wins over inconclusive (3), as baseline compare does
        sys.exit(EXIT_INVALID)
    if inconclusive:
        sys.exit(EXIT_INCONCLUSIVE)


def register(score_sub, judge_sub, positive_int) -> None:
    """Add `eval score checklist` and `eval score pairwise`, and `eval judge wording` and `eval judge agreement`."""
    ck = score_sub.add_parser(
        "checklist",
        help="Required-point coverage per arm: is each expected_topic in the answer? (both polarities)",
    )
    ck.add_argument("--answers", required=True, help="Arms output JSON (arms run --out)")
    ck.add_argument("--questions", required=True, help="Questions JSON whose expected_topics are the points")
    ck.add_argument("--baseline-arm", default=None, dest="baseline_arm",
                    help="Arm the others are compared to (default: the run's baseline_arm)")
    ck.add_argument("--arms", default=None, help="Comma-separated arms to check (default: all)")
    add_model_flag(
        ck, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    ck.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                    help="Judge sampling temperature, recorded as judge_temperature in the output")
    ck.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                    help="Judge calls in flight at once")
    cli_flags.add(ck, "output", "--out", dest="output", default=None,
                    help="Write the checklist.v1 file here, Markdown next to it, and no run directory")
    add_run_flags(ck, "checklist.v1.json with its .md")
    from dokimi.eval.judge_plan import add_plan_flags

    add_plan_flags(ck)  # --dry-run: the calls and their estimated cost, no judge built, nothing written; --max-usd
    ck.set_defaults(func=cmd_eval_checklist)

    jw = judge_sub.add_parser(
        "wording",
        help="Judge-validity under rewrites of the judge prompt, paired against the original on the same pairs",
    )
    jw.add_argument("--answers", required=True, help="Path to answers JSON file")
    jw.add_argument("--product", default=None, help="Library name (default: read from answers file)")
    jw.add_argument("--bases", type=positive_int, default=20, help="Base answers to degrade (default: 20)")
    jw.add_argument("--variants", default=None, help="Comma-separated degradations (default: all)")
    jw.add_argument("--wordings", default=None, help="Comma-separated rewrites (default: all)")
    jw.add_argument("--redraws", type=int, default=1,
                    help="Re-draws of the original prompt, shown as a noise floor; the FRAGILE "
                         "flag is a paired test against the original and does not use them (default: 1)")
    jw.add_argument("--seed", type=int, default=0,
                    help="Seed for choosing the base answers and degradations")
    jw.add_argument("--min-accuracy", type=float, default=DEFAULT_MIN_ACCURACY, dest="min_accuracy",
                    help="Accuracy gate in each condition's report (0-1). FRAGILE uses the paired comparison "
                         f"(default gate: {DEFAULT_MIN_ACCURACY:g})")
    jw.add_argument("--strict", action="store_true",
                    help="Exit 1 when any variant is FRAGILE or a condition has no scored pair")
    add_model_flag(
        jw, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    jw.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                    help="Judge sampling temperature, recorded as judge_temperature in the output")
    jw.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                    help="Judge calls in flight at once")
    cli_flags.add(jw, "output", "--out", dest="output", default=None, help="Output JSON report path")
    from dokimi.eval.judge_plan import add_plan_flags

    add_plan_flags(jw)
    jw.set_defaults(func=cmd_eval_judge_wording)

    cj = judge_sub.add_parser(
        "agreement",
        help="Each arm's delta under several judges and axes, labelled CONSISTENT / JUDGE-DEPENDENT / ...",
    )
    cj.add_argument("--answers", required=True, help="Arms output JSON (arms run --out)")
    cj.add_argument("--judge", dest="judges", action="append", default=None, metavar="PROVIDER/MODEL",
                    help="A judge to re-score with, provider/model (repeatable), e.g. "
                         "--judge amazon-bedrock/us.anthropic.claude-haiku-5-5 "
                         "--judge amazon-bedrock/openai.gpt-oss-120b-1:0")
    cj.add_argument("--checklist", action="append", default=None,
                    help="An `eval score checklist` JSON to include as a coverage measure (repeatable)")
    cj.add_argument("--pairwise", action="append", default=None,
                    help="An `eval score pairwise` JSON to include as a measure (repeatable)")
    cj.add_argument("--validity", action="append", default=None,
                    help="An `eval judge validate` JSON; that judge's measures are marked PASS/FAIL and a "
                         "FAILed judge does not vote in the verdict (repeatable)")
    cj.add_argument("--require-validated", action="store_true", dest="require_validated",
                    help="Only judges that PASSED a --validity gate vote in the verdict")
    cj.add_argument("--questions", default=None, help="Questions JSON; needed for --grounded")
    cj.add_argument("--grounded", action="store_true",
                    help="Re-score against each question's expected_topics as ground truth")
    cj.add_argument("--both", action="store_true",
                    help="With --grounded, keep the ungrounded score as a measure too")
    cj.add_argument("--no-stored", action="store_true", dest="no_stored",
                    help="Leave out the scores the arms run itself recorded")
    cj.add_argument("--product", default=None, help="Library name (default: read from answers file)")
    cj.add_argument("--baseline-arm", default=None, dest="baseline_arm",
                    help="Baseline arm for the deltas (default: the answers file's, else baseline)")
    cj.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                    help="Judge sampling temperature, recorded as judge_temperature in the output")
    cj.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                    help="Judge calls in flight at once")
    cj.add_argument("--strict", action="store_true",
                    help="Exit 4 when an arm is JUDGE-DEPENDENT; exit 3 when an arm is NOT MEASURED or no arm was compared")
    cli_flags.add(cj, "output", "--out", dest="output", default=None,
                    help="Output JSON (default: <answers>_crossjudge.json); Markdown written next to it")
    from dokimi.eval.judge_plan import add_plan_flags

    add_plan_flags(cj)
    cj.set_defaults(func=cmd_eval_cross_judge)

    pw = score_sub.add_parser(
        "pairwise",
        help="Every arm vs the baseline, both answers shown together in both orders; optional escalation",
    )
    pw.add_argument("--answers", required=True, help="Arms output JSON (arms run --out)")
    pw.add_argument("--product", default=None, help="Library name (default: read from answers file)")
    pw.add_argument("--baseline-arm", default=None, dest="baseline_arm",
                    help="Baseline arm for the deltas (default: the answers file's, else baseline)")
    pw.add_argument("--arms", default=None, help="Comma-separated arms to compare (default: all)")
    add_model_flag(
        pw, "--judge", dest="judge_model", provider_dest="judge_provider",
        providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER, default_provider=DEFAULT_JUDGE_PROVIDER,
        help=JUDGE_MODEL_HELP,
        named_dest="judge_provider_named",
    )
    pw.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                    help="Judge sampling temperature, recorded as judge_temperature in the output")
    pw.add_argument("--escalate-model", default=None, dest="escalate_model",
                    help="Re-ask questions the judge left undecided (tie or order-inconsistent) with this model")
    pw.add_argument("--escalate-provider", default=None, dest="escalate_provider", choices=JUDGE_PROVIDERS,
                    help="Provider for --escalate-model")
    pw.add_argument("--escalate-ties", action="store_true", dest="escalate_ties",
                    help="Also escalate questions the judge called TIE in both orders (default: only "
                         "order-inconsistent ones)")
    pw.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                    help="Judge calls in flight at once")
    cli_flags.add(pw, "output", "--out", dest="output", default=None,
                    help="Write the pairwise.v1 file here, Markdown next to it, and no run directory")
    add_run_flags(pw, "pairwise.v1.json with its .md")
    from dokimi.eval.judge_plan import add_plan_flags

    add_plan_flags(pw)  # --dry-run: the calls and their estimated cost, no judge built, nothing written; --max-usd
    pw.set_defaults(func=cmd_eval_pairwise)
