# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Generate one reviewable body patch from judged skill-as-context evidence."""

from __future__ import annotations

import difflib
import hashlib
import json
import math
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from dokimi import process, records
from dokimi.artifacts import ArtifactValidationError
from dokimi.digest import digest_text
from dokimi.eval.question_text import question_text_of
from dokimi.eval.reference_checks import UNSUPPORTED
from dokimi.eval.reference_run import SCORER, grading_by_id, questions_digest
from dokimi.external import skillopt_worker
from dokimi.external.script_checks import python_syntax_problem
from dokimi.files import InputError, read_json_input_bytes
from dokimi.frontmatter import parse_frontmatter_strict
from dokimi.llm import LLM
from dokimi.metrics.example_runner import extract_examples
from dokimi.metrics.usage import UsageRecord
from dokimi.questions.artifact import load_questions
from dokimi.skills.formats import lint_agent_skill
from dokimi.skills.loader import SKILL_CONTEXT_MAX_CHARS, Skill, load_skill
from dokimi.spend import Spend

_CAP = 12
_PROMPT_CHARS = 100_000
_PASS_SCORE = 80
BODY_BUDGET_GUIDANCE = (
    f"The final Markdown body must fit the {SKILL_CONTEXT_MAX_CHARS:,}-character cap. "
    "Replace or shorten existing sections when additions would exceed the cap."
)
_APPLIED = frozenset({
    "applied_append", "applied_append_before_protected_region", "applied_delete",
    "applied_insert_after", "applied_replace",
})


class Example(TypedDict):
    id: str
    question: str
    answer: str
    feedback: str
    score: float


@dataclass(frozen=True)
class ProposalResult:
    candidate: bool
    spend: Spend
    rejections: tuple[str, ...] = ()
    stop_reason: str | None = None


class UnusableProposal(InputError):
    """A paid reply that cannot supply a candidate body."""

    def __init__(self, reason: str, usage: UsageRecord) -> None:
        super().__init__(reason)
        self.usage = usage


class RejectedPatch(UnusableProposal):
    """A paid proposal whose edits cannot all be applied to the seed."""

    def __init__(self, usage: UsageRecord) -> None:
        super().__init__("SkillOpt could not apply every edit", usage)


class FailedEvaluation(InputError):
    """An individual answer or judgment failed to produce a usable score."""


def _example(row: records.Record, arm: str, context_hash: str) -> Example:
    answer = row.answer(arm)
    score = row.scores.get(arm)
    if row.error or not answer or answer.error or not answer.text:
        raise FailedEvaluation("Missing or failed answer")
    if answer.raw.get("truncated") is not False:
        raise FailedEvaluation("Incomplete or truncated answer")
    if not score or score.error or score.incomplete:
        raise FailedEvaluation("Missing, failed or incomplete judgment")
    metadata = answer.raw.get("metadata")
    if (not isinstance(metadata, dict) or metadata.get("arm_kind") != "skill"
            or metadata.get("skill_truncated") is not False or metadata.get("skill_context_sha256") != context_hash):
        raise InputError(f"Question {row.key!r} must use the exact untruncated skill; rerun `arms run`")
    aggregate = score.aggregate
    if aggregate is None or not math.isfinite(aggregate) or not 0 <= aggregate <= 100:
        raise FailedEvaluation("Invalid aggregate score")
    feedback = json.dumps(score.raw.get("reasoning", {}), ensure_ascii=False)
    return {"id": row.key, "question": row.question_text, "answer": answer.text,
            "feedback": feedback, "score": aggregate}


def _training_gradings(path: Path, run: records.Run) -> dict[str, Mapping[str, Any]]:
    try:
        questions = load_questions(path, flag="--training-questions").questions
    except ArtifactValidationError as exc:
        raise InputError(f"--training-questions: {exc}") from exc
    if len(run.records) != len(questions) or {row.key: row.question_text for row in run} != {
        str(question["id"]): question_text_of(question) for question in questions
    }:
        raise InputError("--training-questions must contain the exact question IDs and text in --training")
    meta = run.meta.get("reference_scoring")
    if not isinstance(meta, Mapping) or meta.get("questions_sha256") != questions_digest(questions):
        raise InputError("--training-questions must match the grading digest stamped by reference scoring")
    try:
        return grading_by_id(list(questions))
    except ValueError as exc:
        raise InputError(f"--training-questions: {exc}") from exc


def _failed_checks(score: records.Score, grading: Mapping[str, Any] | None) -> str:
    if grading is None:
        raise InputError("Failed reference verdict requires the matching --training-questions file")
    results = score.raw.get("checks")
    checks = grading["checks"]
    if not isinstance(results, list) or len(results) != len(checks):
        raise InputError("Reference check results do not align with the training grading")
    failures = []
    # mutation-ok[flip-bool]: the explicit length check above already rejects unequal lists.
    for check, result in zip(checks, results, strict=True):
        weight = check.get("weight", 1)
        if (not isinstance(result, Mapping) or result.get("type") != check["type"]
                or result.get("weight", 1) != weight):
            raise InputError("Reference check results do not align with the training grading")
        if result.get("passed") is False and weight > 0 and check["type"] != UNSUPPORTED:
            feedback_check = {key: check[key] for key in ("type", "negate") if key in check}
            # The skill-creator importer's fallback criterion is the expected answer.
            if "criterion" in check and check.get("native") != "expected_output":
                feedback_check["criterion"] = check["criterion"]
            failures.append({"check": feedback_check, "score": result.get("score"), "detail": result.get("detail", "")})
    if not failures:
        raise InputError("Failed reference verdict has no failed checks")
    return json.dumps({"failed_checks": failures}, ensure_ascii=False)


def _training(training: Path, skill: Skill, max_examples: int, *,
              training_questions: Path | None = None,
              check_training: Callable[[dict[str, str]], None] | None = None) -> tuple[list[Example], str]:
    raw, data = read_json_input_bytes(training, flag="--training")
    run = records.read(data, source=str(training))
    arm = f"skill:{skill.name}"
    if run.shape != "arms" or run.meta.get("schema_version") != "arms.v1" or arm not in run.conditions or not run.judged:
        raise InputError(f"--training must be a judged arms.v1 artifact with the {arm!r} arm")
    if check_training is not None:
        check_training({row.key: row.question_text for row in run})
    gradings = _training_gradings(training_questions, run) if training_questions is not None else {}
    context_hash = digest_text(skill.as_context())
    failures = []
    for row in run:
        if row.expected_outcome != records.ANSWER or not row.question_text.strip():
            raise InputError(f"--training question {row.key!r} must be an answer task with nonempty question text")
        try:
            example = _example(row, arm, context_hash)
            score = row.scores[arm]
            if score.raw.get("scorer") == SCORER:
                passed = score.raw.get("passed")
                if not isinstance(passed, bool):
                    raise FailedEvaluation("Missing reference verdict")
                if passed:
                    continue
                example["feedback"] = _failed_checks(score, gradings.get(row.key))
            elif example["score"] >= _PASS_SCORE:
                continue
        except InputError as exc:
            raise InputError(f"--training question {row.key!r}: {exc}") from exc
        failures.append(example)
    failures.sort(key=lambda example: (example["score"], example["id"]))
    return failures[:max_examples], hashlib.sha256(raw).hexdigest()


def _worker(python: Path, request: dict[str, Any]) -> dict[str, Any]:
    try:
        result = process.run(
            [python.absolute(), "-I", str(skillopt_worker.__file__)], input=json.dumps(request),
            env=process.Env.only(("SYSTEMROOT", "WINDIR", "TEMP", "TMP")), timeout=60,
            capture_limit=512_000,
        )
    except OSError as exc:
        raise InputError(f"Cannot start --skillopt-python: {python}") from exc
    if not result.ok or result.truncated:
        raise InputError("SkillOpt worker failed; check the documented interpreter and revision")
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise InputError("SkillOpt worker returned an invalid response") from exc
    if isinstance(payload, dict):
        if isinstance(payload.get("error"), str):
            raise InputError(payload["error"])
        if payload.get("version") == skillopt_worker.VERSION:
            return payload
    raise InputError("SkillOpt worker returned an incompatible response")


def _reflect(python: Path, model: LLM, body: str, examples: list[Example],
             budget: int) -> tuple[str, list[str], UsageRecord]:
    request = {"body": body, "examples": examples, "edit_budget": budget}
    prompt = _worker(python, request)
    system, user = prompt.get("system"), prompt.get("user")
    if not isinstance(system, str) or not isinstance(user, str):
        raise InputError("SkillOpt worker returned an invalid prompt")
    room = SKILL_CONTEXT_MAX_CHARS - body_chars(body)
    system += f"\n\n{BODY_BUDGET_GUIDANCE} This body has {room:,} characters of growth available."
    if len(system) + len(user) > _PROMPT_CHARS:
        raise InputError("SkillOpt prompt exceeds the input budget; reduce --max-examples")
    reply = model.complete(user, system=system)
    if reply.truncated or not reply.text or not reply.text.strip():
        raise UnusableProposal("Optimizer reply was empty or truncated; check --max-output-tokens", reply.usage)
    try:
        result = _worker(python, {**request, "response": reply.text})
    except InputError as exc:
        raise UnusableProposal(f"Could not process the paid reply ({exc})", reply.usage) from exc
    if reason := result.get("invalid_reply"):
        raise UnusableProposal(reason, reply.usage)
    edited, statuses = result.get("body"), result.get("statuses")
    if (not isinstance(edited, str) or not isinstance(statuses, list) or len(statuses) > budget
            or not all(isinstance(status, str) and status in _APPLIED for status in statuses)):
        raise RejectedPatch(reply.usage)
    try:
        validate_body(edited, original=body)
    except InputError as exc:
        raise UnusableProposal(str(exc), reply.usage) from exc
    return edited, statuses, reply.usage


def body_chars(body: str) -> int:
    return len(body.replace("\r\n", "\n").replace("\r", "\n").strip())


def validate_body(body: str, *, original: str | None = None) -> None:
    size = body_chars(body)
    if not size:
        raise InputError("Candidate has an empty body")
    if size > SKILL_CONTEXT_MAX_CHARS:
        raise InputError(f"Candidate body is {size:,} characters and exceeds the "
                         f"skill arm's {SKILL_CONTEXT_MAX_CHARS:,}-character cap")
    try:
        body.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise InputError("Candidate body is not valid UTF-8") from exc
    if original is None or body == original:
        return
    existing = set(extract_examples(original))
    for index, example in enumerate(extract_examples(body), start=1):
        language, code = example
        if language in ("python", "python3", "py") and example not in existing:
            problem = python_syntax_problem(code, Path("SKILL.md"))
            if problem:
                raise InputError(f"Python example {index} in the skill body does not parse ({problem})")


def rejection_report(rejections: tuple[str, ...]) -> str:
    return "".join(f"- Rejected proposal: {' '.join(reason.split())}\n" for reason in rejections)


def _candidate_text(seed: str, old_body: str, new_body: str) -> str:
    if old_body == new_body:
        return seed
    lines = seed.splitlines(keepends=True)
    closing = next(i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---")
    original = "".join(lines[closing + 1:])
    leading = original[:len(original) - len(original.lstrip("\r\n"))]
    trailing = original[len(original.rstrip("\r\n")):]
    ending = "\r\n" if lines[closing].endswith("\r\n") else "\n"
    normalized = new_body.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return "".join(lines[:closing + 1]) + leading + normalized.replace("\n", ending) + trailing


def write_bundle(bundle: Path, skill: Skill, candidate: str) -> None:
    bundle.mkdir()
    (bundle / "SKILL.md").write_bytes(candidate.encode("utf-8", errors="strict"))
    for resource in skill.resources:
        destination = bundle / resource.relative_to(skill.path.parent)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resource, destination, follow_symlinks=False)


def _write(out: Path, skill: Skill, seed: str, candidate: str, report: str) -> bool:
    out.mkdir(parents=True, exist_ok=False)
    try:
        if candidate != seed:
            write_bundle(out / skill.name, skill, candidate)
            diff = difflib.unified_diff(
                seed.splitlines(keepends=True), candidate.splitlines(keepends=True),
                "a/SKILL.md", "b/SKILL.md",
            )
            patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
            (out / "proposal.diff").write_bytes(patch.encode("utf-8", errors="strict"))
            report += f"- Candidate SKILL.md SHA-256: `{digest_text(candidate)}`\n"
            report += "\nReview the draft and evaluate it on held-out tasks before adopting it.\n"
        (out / "proposal.md").write_text(report, encoding="utf-8", errors="replace")
    except BaseException:
        shutil.rmtree(out)
        raise
    return candidate != seed


def _load_seed(skill_path: Path, out: Path) -> tuple[Skill, str]:
    try:
        skill = load_skill(skill_path)
        seed = skill.path.read_bytes().decode("utf-8")
    except (OSError, ValueError) as exc:
        raise InputError(f"Cannot load seed skill {skill_path}: {exc}") from exc
    meta, snapshot_body = parse_frontmatter_strict(seed)
    problems = lint_agent_skill(meta, Path(skill.name) / "SKILL.md")
    if problems:
        raise InputError(f"Seed cannot be packaged: {'; '.join(problems)}")
    if (snapshot_body != skill.body or str(meta["name"]).strip() != skill.name
            or str(meta["description"]).strip() != skill.description):
        raise InputError("Seed changed while it was read; rerun with a stable bundle")
    if out.exists() or out.is_symlink() or out.resolve().is_relative_to(skill.path.parent.resolve()):
        raise InputError("--out-dir must be a new directory outside the seed skill bundle")
    if skill.path.is_symlink() or any(resource.is_symlink() for resource in skill.resources):
        raise InputError("Seed skill and its resources must be regular files; package symlinks before proposing")
    validate_body(skill.body)
    return skill, seed


def _validate_limits(max_examples: int, edit_budget: int) -> None:
    if not (1 <= max_examples <= _CAP and 1 <= edit_budget <= _CAP):
        raise InputError(f"--max-examples and --max-edits must be between 1 and {_CAP}")


def propose(skill_path: Path, training: Path, out: Path, *, python: Path, model: LLM,
            max_examples: int, edit_budget: int, training_questions: Path | None = None,
            check_training: Callable[[dict[str, str]], None] | None = None) -> ProposalResult:
    """Write a proposal report and any draft, retaining usage and rejection reasons."""
    _validate_limits(max_examples, edit_budget)
    skill, seed = _load_seed(skill_path, out)
    examples, training_hash = _training(
        training, skill, max_examples, training_questions=training_questions, check_training=check_training,
    )
    if len(json.dumps(examples, ensure_ascii=False)) + len(skill.body) > _PROMPT_CHARS:
        raise InputError("Training evidence exceeds the input budget; reduce --max-examples")
    rejections: tuple[str, ...] = ()
    try:
        body, statuses, usage = (
            _reflect(python, model, skill.body, examples, edit_budget)
            if examples else (skill.body, [], UsageRecord(n_calls=0))
        )
    except UnusableProposal as exc:
        body, statuses, usage = skill.body, [], exc.usage
        rejections = (str(exc),)
    candidate = _candidate_text(seed, skill.body, body)
    cost_text = f"{usage.cost_usd:.6g}" if usage.cost_usd is not None else "unknown"
    report = (
        f"# SkillOpt proposal for {skill.name}\n\n"
        f"- Outcome: {'candidate' if candidate != seed else 'no change'}\n"
        f"- SkillOpt version: {skillopt_worker.VERSION if examples else 'not invoked'}\n"
        f"- Optimizer model: `{model.provider}/{model.model}`\n"
        f"- Optimizer usage: {usage.n_calls} {'reply' if usage.n_calls == 1 else 'replies'}, "
        f"{usage.prompt_tokens} input and {usage.completion_tokens} output tokens, cost {cost_text} USD"
        f"{' (cached response)' if usage.replayed else ''}\n"
        f"- Training artifact SHA-256: `{training_hash}`\n"
        f"- Seed SKILL.md SHA-256: `{digest_text(seed)}`\n"
        f"- Sampled training question IDs: `{json.dumps([example['id'] for example in examples])}`\n"
        f"- Applied edits: {len(statuses)} of a budget of {edit_budget}\n"
        f"{rejection_report(rejections)}"
    )
    try:
        changed = _write(out, skill, seed, candidate, report)
    except OSError as exc:
        raise InputError(f"Cannot write proposal to {out}: {exc}") from exc
    return ProposalResult(changed, Spend.of((usage,)), rejections)
