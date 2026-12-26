# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Execute the paired skill pilot and write its evidence report."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any

from dokimi import __version__, cli_output, llm, records
from dokimi.artifacts import run_id
from dokimi.atomic_write import write_text_atomic
from dokimi.commands.skill_create import render_command
from dokimi.digest import digest_text
from dokimi.eval.arm_runner import (
    ANSWER_PROMPT_PLAIN,
    CONTEXT_PROMPT_PREFIX,
    CONTEXT_PROMPT_SUFFIX,
    MAX_CONTEXT_CHARS,
)
from dokimi.eval.checklist import point_prompts
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.eval.question_text import require_question_text
from dokimi.eval.reference_checks import JUDGED, check_values, judge_point
from dokimi.eval.reference_run import grading_by_id
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_INFRA, EXIT_USAGE
from dokimi.files import InputError
from dokimi.llm import ANSWER_PROVIDERS, ATTEMPTS
from dokimi.llm_cli import backend
from dokimi.llm_pricing import list_cost_usd
from dokimi.measure import as_float
from dokimi.questions.artifact import QuestionSet, load_questions, save_questions_artifact
from dokimi.report import fmt
from dokimi.skills.loader import SKILL_CONTEXT_MAX_CHARS, load_skill, resolve_skill_file
from dokimi.spend import Spend
from dokimi.spend_preview import cap_refusal
from dokimi.task_formats.imports.common import PROMPT_VERBATIM
from dokimi.treatments.specs import parse_arm_spec, split_arm_list

logger = logging.getLogger(__name__)

BASELINE = "baseline"
JUDGE_REPLY_TOKENS = 256  # Planning assumption. Reference scoring uses the provider default.
CHECK_CHANGES = {
    ("Fail", "Pass"): "Gained",
    ("Pass", "Fail"): "Lost",
    ("Fail", "Fail"): "Still missing",
    ("Pass", "Pass"): "Kept",
}


def _require_route(value: str, flag: str, providers: Iterable[str]) -> None:
    provider, _, model = value.partition("/")
    if provider not in providers or not model.strip():
        raise InputError(f"{flag} must be a supported PROVIDER/MODEL route, got {value!r}")


def _skill_spec(skill_path: Path) -> str:
    spec = f"skill:{skill_path}"
    parts = parse_arm_spec(spec)
    if split_arm_list(spec) != [spec] or len(parts) != 1 or parts[0].arg != str(skill_path):
        raise InputError(f"--skill {skill_path} contains characters reserved by the arms grammar")
    return spec


def _inputs(skill_path: Path, output: Path, questions: list[dict]) -> None:
    if not skill_path.is_dir():
        raise InputError(f"--skill {skill_path} must be a directory containing SKILL.md")
    if output.is_relative_to(skill_path):
        raise InputError("--out-dir must be outside the skill directory")
    if output.exists():
        raise InputError(f"--out-dir {output} already exists. Choose a fresh directory for each run.")
    if not questions:
        raise InputError("--questions contains no cases. Check the eval import report.")
    grading = grading_by_id(list(questions))
    for q in questions:
        require_question_text(q)
        block = grading.get(str(q["id"]))
        if block is None or records.outcome_of(q) != records.ANSWER:
            raise InputError(f"question {q['id']!r} must have answer grading checks from eval import")
        for index, check in enumerate(block["checks"]):
            if not isinstance(check.get("negate", False), bool):
                raise InputError(f"question {q['id']!r}, check {index}: negate must be a Boolean")


def _prompt_plan(questions: list[dict], context: str) -> tuple[list[str], list[str]]:
    answer_prompts: list[str] = []
    judge_prompts: list[str] = []
    prefix = CONTEXT_PROMPT_PREFIX.format(context=context[:MAX_CONTEXT_CHARS])
    for q in questions:
        text = require_question_text(q)
        if q.get("prompt_style") == PROMPT_VERBATIM:
            answer_prompts.extend((text, prefix + text))
        else:
            answer_prompts.extend((ANSWER_PROMPT_PLAIN.format(question=text),
                                   prefix + CONTEXT_PROMPT_SUFFIX.format(question=text)))
        points = [judge_point(check) for check in q["grading"]["checks"] if check["type"] in JUDGED]
        prompts = point_prompts(text, "", points)
        judge_prompts.extend(prompts * 2)  # Each polarity is asked for both arms.
    return answer_prompts, judge_prompts


def _price(prompts: list[str], model: str, provider: str, reply_tokens: int, *, answer_tokens: int = 0) -> float | None:
    if not prompts:
        return 0.0
    if backend(provider) is not None:
        return None
    prices = [list_cost_usd(model, provider, len(p) // 4 + 1 + answer_tokens, reply_tokens) for p in prompts]
    if any(p is None for p in prices):
        return None
    return as_float(sum(p for p in prices if p is not None))


def _plan(args: argparse.Namespace, answer: argparse.Namespace, judge: argparse.Namespace,
          questions: list[dict], context: str) -> tuple[str, dict[str, Any]]:
    answer_prompts, judge_prompts = _prompt_plan(questions, context)
    answer_usd = _price(answer_prompts, answer.model, answer.provider, args.max_output_tokens)
    judge_usd = _price(judge_prompts, judge.judge_model, judge.judge_provider, JUDGE_REPLY_TOKENS,
                       answer_tokens=args.max_output_tokens)
    estimate = None if answer_usd is None or judge_usd is None else as_float(answer_usd + judge_usd)
    context_digest = digest_text(context[:MAX_CONTEXT_CHARS])
    lines = [
        f"Skill pilot plan with Dokimi {__version__}",
        f"Skill directory: {args.skill}",
        f"Injected skill digest: {context_digest}",
        f"Questions: {args.questions}",
        f"Output directory: {args.out_dir}",
        f"Answer requests: {len(answer_prompts)} for {len(questions)} cases on {args.model} ({fmt.usd(answer_usd)})",
        f"Reference judge requests: {len(judge_prompts)} on {args.judge} ({fmt.usd(judge_usd)})",
        f"Estimated total at local list prices: {fmt.usd(estimate) if estimate is not None else 'unknown'}",
        f"Assumes about four characters per prompt token, {args.max_output_tokens} tokens per answer "
        f"and {JUDGE_REPLY_TOKENS} tokens per judge reply. The answer limit is sent to the provider.",
        f"Request counts assume first-attempt success. The judge permits up to {ATTEMPTS} draws per polarity. "
        "Provider retries and billing adjustments are outside the estimate.",
        "The USD limit applies to this estimate before execution. Provider billing can exceed it.",
    ]
    if args.max_usd is not None:
        lines.append(f"Preflight budget: ${args.max_usd:g}")
    data = {
        "mode": "execute" if args.execute else "plan",
        "skill": str(args.skill),
        "skill_context_sha256": context_digest,
        "questions": str(args.questions),
        "out_dir": str(args.out_dir),
        "cases": len(questions),
        "model": args.model,
        "judge": args.judge,
        "answer_requests": len(answer_prompts),
        "judge_requests": len(judge_prompts),
        "answer_estimated_usd": answer_usd,
        "judge_estimated_usd": judge_usd,
        "estimated_usd": estimate,
        "max_usd": args.max_usd,
        "max_output_tokens": args.max_output_tokens,
        "assumed_judge_reply_tokens": JUDGE_REPLY_TOKENS,
    }
    return "\n".join(lines), data


def _check_status(score: records.Score | None, index: int) -> str:
    checks = score.raw.get("checks", []) if score else []
    if index >= len(checks):
        return "Unmeasured"
    check = checks[index]
    if check.get("passed") is True:
        return "Pass"
    if check.get("score") == 0.5:
        return "Disputed"
    return "Fail" if check.get("passed") is False else "Unmeasured"


def _has_successful_grade(run: records.Run) -> bool:
    return any(score.error is None for record in run for score in record.scores.values())


def _arm_result(rec: records.Record, arm: str) -> tuple[str, records.Score | None]:
    answer = rec.answers.get(arm)
    scorer = rec.scores.get(arm)
    if answer is None:
        return rec.error or "Missing answer", None
    if answer.error:
        return answer.error, None
    if answer.raw.get("truncated"):
        return "Output limit reached", None
    if scorer is None:
        return "Missing score", None
    if scorer.error:
        return scorer.error, None
    if scorer.aggregate is None:
        return "Unscored", scorer
    verdict = "Pass" if scorer.raw.get("passed") else "Fail"
    return f"{verdict} ({scorer.aggregate:g}/100)", scorer


def _match_label(check: dict) -> str:
    locations = {"any": "anywhere", "begin": "at the start", "end": "at the end", "exact": "whole answer"}
    options = [locations[check.get("location", "end")]]
    for field, default, label in (
        ("ignore_case", True, "case-sensitive"),
        ("ignore_punctuation", True, "literal punctuation"),
        ("strip", True, "preserve whitespace"),
        ("numeric", False, "numeric comparison"),
    ):
        if bool(check.get(field, default)) != default:
            options.append(label)
    return f"match {check.get('mode', 'any')} of {check_values(check)} ({', '.join(options)})"


def _check_label(check: dict) -> str:
    kind = check["type"]
    if kind in JUDGED:
        label = judge_point(check)
    elif kind == "match":
        label = _match_label(check)
    elif kind == "json":
        label = "contains a JSON object or array" if check.get("contains") else "whole answer is JSON"
        if values := check_values(check):
            label += f" matching {values}"
    else:
        options = {k: v for k, v in check.items() if k not in {"type", "negate", "weight"}}
        label = f"{kind} {json.dumps(options, ensure_ascii=False, sort_keys=True)}"
    if check.get("negate"):
        label = f"not ({label})"
    if check.get("weight") == 0:
        label += " (weight 0)"
    return label


def _case_lines(q: dict, rec: records.Record, candidate: str, observations: dict[str, Counter[str]]) -> list[str]:
    baseline_summary, baseline = _arm_result(rec, BASELINE)
    skill_summary, skill = _arm_result(rec, candidate)
    lines = [
        "", f"### Case {fmt.code_cell(q['id'])}", "",
        f"- Baseline — {fmt.code_cell(baseline_summary)}",
        f"- Candidate — {fmt.code_cell(skill_summary)}", "",
        "| Expectation | Baseline | Candidate | Change |",
        "| --- | --- | --- | --- |",
    ]
    for index, check in enumerate(q["grading"]["checks"]):
        left, right = (_check_status(score, index) for score in (baseline, skill))
        change = CHECK_CHANGES.get((left, right), "Unresolved")
        observations[change][rec.key] += 1
        for status in {left, right} & {"Unmeasured", "Disputed"}:
            observations[status][rec.key] += 1
        lines.append(f"| {fmt.code_cell(_check_label(check))} | {left} | {right} | {change} |")
    return lines


def _next_steps(observations: dict[str, Counter[str]]) -> list[str]:
    actions = {
        "Unmeasured": (
            "Recover missing evidence",
            "Inspect the saved errors or check details. Fix call failures before retrying and raise "
            "`--max-output-tokens` for both arms if either answer hit its limit. Replace unsupported checks "
            "with verifiable expectations.",
        ),
        "Disputed": (
            "Review judge disagreements",
            "Read the expectation and both answers by hand. Clarify an ambiguous expectation before rerunning.",
        ),
        "Lost": (
            "Investigate losses",
            "Compare the paired answers and narrow or correct any instruction that appears to cause the regression.",
        ),
        "Still missing": (
            "Address unmet needs",
            "Check whether the expectation is in scope for the skill. Add focused guidance for recurring gaps.",
        ),
        "Gained": (
            "Preserve gains",
            "Identify guidance that supports the improvement and check that the same expectations pass after edits.",
        ),
        "Kept": (
            "Keep passing controls",
            "Retain useful controls. If most expectations already pass without the skill, add development cases "
            "for unmet needs the skill is meant to address.",
        ),
    }
    lines = ["", "## Recommended next steps", ""]
    for status, (label, action) in actions.items():
        if cases := observations.get(status):
            listed = ", ".join(fmt.code_cell(case) for case in cases)
            lines.append(f"- **{label}** for {listed}. {action}")
    lines += [
        "- After fixes or edits, rerun the same development cases with the same model routes and a fresh "
        "`--out-dir`. Use the same output limit unless addressing truncation. Repeat with "
        "`DOKIMI_RESPONSE_CACHE` unset if the decision depends on variation between calls.",
        "- Review any losses or unresolved checks that could change the decision before using the holdout. "
        "Once the development results support the decision, freeze the candidate and settings. "
        "Import the reserved cases separately, run the leak check, and run a holdout pilot in a fresh "
        "`--out-dir`. Reserve new holdout cases if these results inform another edit.",
    ]
    return lines


def _report(path: Path, source: Path, questions: list[dict], candidate: str, plan: str, *, scores: bool) -> Path:
    run = records.load(source)
    by_id = {r.key: r for r in run}
    observations: dict[str, Counter[str]] = defaultdict(Counter)
    cases: list[str] = []
    for q in questions:
        rec = by_id.get(str(q["id"]), records.Record(q["id"]))
        cases.extend(_case_lines(q, rec, candidate, observations))
    counts = ", ".join(f"{sum(observations[label].values())} {label.lower()}"
                       for label in (*CHECK_CHANGES.values(), "Unresolved"))
    lines = ["# Skill pilot", "", "## Plan", "", *(f"- {fmt.code_cell(line)}" for line in plan.splitlines()),
             "", "The pilot snapshots only `SKILL.md`. The candidate's saved judge context omits the bundled-file "
             "inventory. Supply the original inventory if you rescore the answers to verify file citations.",
             "", "## Results", "", counts + ".", ""]
    if scores:
        lines.append("Both answers and their check decisions are in [the scored arms artifact](reference-scored.arms.v1.json).")
    else:
        lines.append("Answer generation stopped before reference scoring. See the [saved answers](arms/arms.v1.json) "
                     "and [run status](arms/run.json) for details.")
    if (path / "arms" / "arms.v1.md").is_file():
        lines += ["", "Answer usage and available cost are in [the original arms report](arms/arms.v1.md). "
                  "Use provider usage records to reconcile the reference judge and retries."]
    lines.extend(_next_steps(observations))
    lines += ["", "## Cases", *cases]
    report = path / "pilot.md"
    write_text_atomic(report, "\n".join(lines) + "\n", errors="replace")
    return report


def _preview_only(args: argparse.Namespace, data: dict[str, Any]) -> bool:
    if cap_refusal(args.max_usd, {"usd": data["estimated_usd"]}):
        refusal = f"the preflight estimate is unknown or exceeds --max-usd {args.max_usd:g}. No model was called."
        if args.legacy_refusal:
            raise InputError(refusal)
        if args.json:
            cli_output.emit_estimate(args.cli_kind, data, cap_usd=args.max_usd, refusal=refusal)
        else:
            print(f"Error: {refusal}", file=sys.stderr)
        raise SystemExit(EXIT_INCONCLUSIVE)
    if not args.execute:
        if args.json:
            cli_output.emit_estimate(args.cli_kind, data, cap_usd=args.max_usd)
        else:
            print("Plan only. No models were called and no output was written.")
        return True
    return False


def _failure_document(args: argparse.Namespace, error: Exception | SystemExit | KeyboardInterrupt, data: dict[str, Any],
                      artifacts: dict[str, str], spend: Spend) -> dict[str, Any]:
    cost = cli_output.cost_from_spend(spend)
    if isinstance(error, KeyboardInterrupt):
        kept = "answers" in artifacts or "partial_answers" in artifacts
        return cli_output.envelope(
            args.cli_kind, run_id=cli_output.current_run_id(), status="partial" if kept else "failed",
            reason="Pilot interrupted. Check provider usage before retrying.", data=data if kept else None,
            artifacts=artifacts, cost=cost)
    code = "infra"
    message = str(error) or type(error).__name__
    reason = f"the run failed: {message}"
    if isinstance(error, SystemExit):
        if error.code not in (EXIT_USAGE, EXIT_INFRA):
            return cli_output.stop_document(
                args.cli_kind, data if "answers" in artifacts else None, error, artifacts=artifacts, cost=cost)
        code = "input" if error.code == EXIT_USAGE else "infra"
        message = "see stderr"
        reason = f"exit {error.code}: {message}"
    elif isinstance(error, InputError):
        code = error.error_code
    elif isinstance(error, (OSError, ValueError, RecursionError)):
        code = "input"  # run_pilot converts these to InputError
    next_steps = cli_output.input_help_steps(cli_output.input_help_argv(args)) if code == "input" else []
    return cli_output.envelope(
        args.cli_kind, run_id=cli_output.current_run_id(), status="failed", reason=reason,
        error=cli_output.error_object(code, message), artifacts=artifacts, cost=cost, next_steps=next_steps)


def _published(paths: dict[str, Path]) -> dict[str, str]:
    artifacts = {}
    for key, path in paths.items():
        try:
            if path.is_file():
                artifacts[key] = str(path)
        except OSError:
            continue  # An inaccessible path cannot be confirmed as published.
    return artifacts


@contextmanager
def _preserve_paid_evidence(args: argparse.Namespace, data: dict[str, Any], paths: dict[str, Path],
                            spend: Spend) -> Iterator[None]:
    try:
        yield
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        cli_output.emit(_failure_document(args, exc, data, _published(paths), spend))
        raise


def _run_answer(args: argparse.Namespace, answer: argparse.Namespace, answers: Path, questions: list[dict],
                candidate: str, plan: str) -> None:
    try:
        answer.func(answer)
    except SystemExit:
        try:
            if answers.is_file():
                report = _report(args.out_dir, answers, questions, candidate, plan, scores=False)
                print(f"Wrote {report}")
        except Exception:
            logger.exception("Could not write the stopped pilot report")
        raise


def _run_pilot(args: argparse.Namespace, question_set: QuestionSet, skill_path: Path, spec: str) -> None:
    questions = question_set.questions
    skill = load_skill(skill_path)
    context = skill.as_context()
    snapshot = args.out_dir / "questions.json"
    answer_dir = args.out_dir / "arms"
    answers = answer_dir / "arms.v1.json"
    scored = args.out_dir / "reference-scored.arms.v1.json"
    answer = args.parse_command(["arms", "run", "--product", skill.name, "--questions", str(snapshot),
                         "--arm", BASELINE, "--arm", spec, "--model", args.model,
                         "--max-output-tokens", str(args.max_output_tokens), "--out-dir", str(answer_dir)])
    judge = args.parse_command(["eval", "score", "reference", "--answers", str(answers), "--questions", str(snapshot),
                        "--judge", args.judge, "--out", str(scored)])
    answer.exit_on_lost_calls = judge.exit_on_lost_calls = False  # the pilot reports lost cells itself
    with cli_output.quiet_stdout() if args.json else nullcontext():
        plan, data = _plan(args, answer, judge, questions, context)
    truncated = len(skill.body.strip()) > SKILL_CONTEXT_MAX_CHARS or len(context) > MAX_CONTEXT_CHARS
    data["skill_context_truncated"] = truncated
    if truncated:
        plan += "\nSkill context is truncated by the injection limit."
    output = sys.stderr if args.json else sys.stdout
    print(plan, file=output, flush=True)
    if _preview_only(args, data):
        return
    run_id()
    args.out_dir.mkdir(parents=True)
    save_questions_artifact(question_set.artifact, snapshot)
    candidate = f"skill:{skill.name}"
    # This pilot owns a fresh output directory, so the arms checkpoint uses the first available name.
    paths = {
        "questions": snapshot, "answers": answers, "partial_answers": answers.with_suffix(".partial.json"),
        "scored": scored, "report": args.out_dir / "pilot.md",
    }
    spend = Spend()
    lock = Lock()
    adapter = llm._default_adapter

    def metered(request: llm.Request) -> llm.Reply:
        usage = None
        try:
            reply = adapter(request)
            usage = reply.usage
            return reply
        finally:
            with lock:
                spend.add_call(usage)

    with _preserve_paid_evidence(args, data, paths, spend) if args.json else nullcontext():
        # LLM response-cache hits bypass the adapter. Each provider retry reaches it again.
        with llm.use_adapter(metered), cli_output.quiet_stdout() if args.json else nullcontext():
            _run_answer(args, answer, answers, questions, candidate, plan)
            judge.func(judge)
        report = _report(args.out_dir, scored, questions, candidate, plan, scores=True)
        print(f"Wrote {report}", file=output)
        has_grades = _has_successful_grade(records.load(scored))
    if not has_grades:
        reason = "No pilot grades succeeded."
        print(f"{reason} Re-score the saved answers with: " + render_command([
            "dokimi", "eval", "score", "reference", "--answers", str(answers),
            "--questions", str(snapshot), "--judge", args.judge, "--out", str(scored),
        ]), file=sys.stderr)
        if args.json:
            cli_output.emit_leaf(args.cli_kind, data, status="partial", reason=reason,
                                 artifacts=_published(paths), cost=cli_output.cost_from_spend(spend))
        raise SystemExit(EXIT_FAILURE)
    if args.json:
        cli_output.emit_leaf(args.cli_kind, data, artifacts=_published(paths), cost=cli_output.cost_from_spend(spend))


def _run(args: argparse.Namespace) -> None:
    _require_route(args.model, "--model", ANSWER_PROVIDERS)
    _require_route(args.judge, "--judge", JUDGE_PROVIDERS)
    args.skill = args.skill.resolve()
    args.out_dir = args.out_dir.resolve()
    question_set = load_questions(args.questions, flag="--questions")
    _inputs(args.skill, args.out_dir, question_set.questions)
    spec = _skill_spec(args.skill)
    if not args.execute:
        _run_pilot(args, question_set, args.skill, spec)
        return

    skill_file = resolve_skill_file(args.skill)
    with TemporaryDirectory(prefix="dokimi-skill-pilot-") as folder:
        # The loader uses the directory name when frontmatter omits the skill name.
        frozen_skill = Path(folder) / args.skill.name
        frozen_skill.mkdir()
        copyfile(skill_file, frozen_skill / skill_file.name)
        _run_pilot(args, question_set, frozen_skill, _skill_spec(frozen_skill))


def run_pilot(args: argparse.Namespace) -> None:
    if args.execute and args.max_usd is None:
        raise InputError("--execute requires --max-usd for the preflight estimate")
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    try:
        _run(args)
    except InputError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(str(exc)) from exc
