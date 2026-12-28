# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Evaluate a frozen proposal on questions unseen by the optimizer."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import mean

from dokimi import records
from dokimi.artifacts import ArtifactValidationError, save_artifact
from dokimi.atomic_write import write_bytes_in_place_or_atomic
from dokimi.digest import digest_text, tree_digest
from dokimi.eval import leakgate
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.eval.question_text import ground_truth_from_topics, require_question_text
from dokimi.eval.stats import paired_test
from dokimi.external.skill_arms import run_arms
from dokimi.files import InputError
from dokimi.questions.artifact import load_questions
from dokimi.spend import Spend


def load_examples(path: Path, flag: str) -> dict[str, dict]:
    try:
        questions = load_questions(path, flag=flag).questions
    except ArtifactValidationError as exc:
        raise InputError(f"{flag}: {exc}") from exc
    examples: dict[str, dict] = {}
    for index, question in enumerate(questions):
        identifier = str(records.question_id(question))
        if identifier in examples:
            raise InputError(f"{flag} uses duplicate question ID {identifier!r}")
        require_question_text(question, index)
        examples[identifier] = question
    if not examples:
        raise InputError(f"{flag} must contain at least one question")
    return examples


def question_texts(questions: dict[str, dict]) -> dict[str, str]:
    return {key: require_question_text(q, i) for i, (key, q) in enumerate(questions.items())}


def require_disjoint(left: dict[str, str], right: dict[str, str], label: str) -> None:
    left_text = {" ".join(text.casefold().split()) for text in left.values()}
    right_text = {" ".join(text.casefold().split()) for text in right.values()}
    if left.keys() & right.keys() or left_text & right_text:
        raise InputError(f"{label} must be disjoint by ID and text")


def _spend(metrics: dict, calls: str, known: str, dollars: str) -> Spend:
    tokens = metrics.get("paid_tokens", metrics)
    return Spend(
        calls=metrics[calls], replayed_calls=metrics.get("replayed_calls", 0),
        unpriced_calls=metrics[calls] - metrics[known],
        prompt_tokens=tokens["prompt_tokens"], completion_tokens=tokens["completion_tokens"],
        total_tokens=tokens["total_tokens"], spent_usd=metrics[dollars] or 0,
    )


def run_spend(raw: dict) -> Spend:
    total = _spend(raw["judge_metrics"], "calls", "cost_known_calls", "cost_usd")
    for metrics in raw["cost_summary"].values():
        total += _spend(metrics, "total_llm_calls", "cost_known_n", "total_cost_usd")
    return total


def _scores(raw: dict, arm: str, ids: list[str]) -> list[float] | None:
    scores = {}
    for row in records.read(raw):
        answer = row.answer(arm)
        score = row.scores.get(arm)
        value = score.aggregate if score else None
        if (row.error or not answer or answer.error or not answer.text or answer.raw.get("truncated") is not False
                or answer.raw.get("metadata", {}).get("skill_truncated") is True
                or not score or score.error or score.incomplete
                or value is None or not math.isfinite(value) or not 0 <= value <= 100):
            return None
        scores[row.key] = value
    return [scores[key] for key in ids] if scores.keys() == set(ids) else None


def proposal_references(question: dict, from_topics: bool) -> dict:
    reference = question.get("ground_truth_chunk")
    if not reference and from_topics:
        reference = ground_truth_from_topics(question)
    expected = leakgate.expected_texts(question)
    if not reference:
        return {**question, "ground_truth_chunk": "\n".join(expected)} if expected else question
    if reference in expected:
        return question
    grading = question.get("grading") or {}
    checks = [*(grading.get("checks") or []), {"type": "judge", "reference": reference}]
    return {**question, "grading": {**grading, "checks": checks}}


def _run_targets(targets: tuple[tuple[str, Path, Path, ArmsRunConfig, list[str]], ...], cases: list[dict],
                 arm: str, out: Path, evidence: dict[str, str]) -> tuple[dict[str, dict], Spend, str | None]:
    """Run and save each holdout arms run; stop after one the answerer stopped."""
    results: dict[str, dict] = {}
    spend = Spend()
    for variant, _, source, config, specs in targets:
        raw = run_arms(config, specs, cases)
        for row in raw["answers"]:
            answer = row.get("arms", {}).get(arm)
            if answer and "skill_path" in answer.get("metadata", {}):
                answer["metadata"]["skill_path"] = str((source / "SKILL.md").resolve())
        path = out / f"holdout-{variant}.json"
        save_artifact("arms", raw, path)
        evidence[f"holdout_{variant}"] = str(path)
        results[variant] = raw
        spend += run_spend(raw)
        if terminated := raw.get("terminated"):
            return results, spend, str(terminated.get("reason") or "the answerer stopped the run")
    return results, spend, None


@dataclass
class HoldoutResult:
    status: str
    spend: Spend = field(default_factory=Spend)
    artifacts: dict[str, str] = field(default_factory=dict)
    stop_reason: str | None = None


@dataclass(frozen=True)
class Holdout:
    path: Path
    questions: dict[str, dict]
    arms: ArmsRunConfig

    def check_training(self, visible: dict[str, str]) -> None:
        require_disjoint(visible, question_texts(self.questions), "Holdout and training/validation questions")

    def evaluate(self, seed: Path, draft: Path | None, out: Path, *, seed_source: Path) -> HoldoutResult:
        report = out / "proposal.md"
        initial = report.read_text(encoding="utf-8")

        def record(lines: str) -> None:
            write_bytes_in_place_or_atomic(report, (initial + lines).encode("utf-8", errors="replace"))

        if draft is None:
            record("\n## Held-out evaluation\n\n- Outcome: no candidate\n")
            return HoldoutResult("no_candidate")
        arm = f"skill:{seed.name}"
        cases = list(self.questions.values())
        frozen = (
            "\n## Held-out evaluation\n\n"
            f"- Question set SHA-256 (normalized records): `{digest_text(json.dumps(cases, sort_keys=True))}`\n"
            f"- Seed bundle SHA-256: `{tree_digest(seed, tracked={})}`\n"
            f"- Draft bundle SHA-256: `{tree_digest(draft, tracked={})}`\n"
            f"- Models: `{self.arms.provider}/{self.arms.model}` answerer, "
            f"`{self.arms.judge_provider}/{self.arms.judge_model}` judge\n"
        )
        record(frozen + "- Outcome: evaluation pending\n")
        evidence = {}
        leak_status = {}
        cases = [proposal_references(q, self.arms.grounded_from_topics) for q in cases]
        targets = (
            ("seed", seed, seed_source, self.arms, ["baseline", f"skill:{seed}"]),
            ("draft", draft, out / draft.name, replace(self.arms, baseline_arm=arm), [f"skill:{draft}"]),
        )
        for variant, bundle, source, _, _ in targets:
            warnings: list[str] = []
            result = leakgate.run(leakgate.read_skill(bundle, skipped=warnings), cases)
            path = out / f"holdout-{variant}-leak.json"
            save_artifact("leak", {**result, "skill_path": str(source), "questions_path": str(self.path),
                                   "split_path": None, "lock_path": None, "warnings": warnings}, path)
            evidence[f"holdout_{variant}_leak"] = str(path)
            leak_status[variant] = result["status"]
        frozen += f"- Verbatim overlap check: {leak_status['seed']} seed, {leak_status['draft']} draft\n"
        if leakgate.BLOCKED in leak_status.values():
            record(frozen + "- Outcome: blocked by overlap check\n")
            return HoldoutResult("blocked", artifacts=evidence)

        results, spend, stopped = _run_targets(targets, cases, arm, out, evidence)
        dollars = spend.usd
        frozen += (f"- Evaluation usage: {spend.calls} calls, {spend.total_tokens} tokens, "
                   f"{dollars if dollars is not None else 'unknown'} USD\n")
        if stopped is not None:
            record(frozen + f"- Outcome: stopped ({stopped})\n")
            return HoldoutResult("stopped", spend, evidence, stopped)
        ids = list(self.questions)
        no_skill = _scores(results["seed"], "baseline", ids)
        original = _scores(results["seed"], arm, ids)
        candidate = _scores(results["draft"], arm, ids)
        if no_skill is None or original is None or candidate is None:
            record(frozen + "- Outcome: inconclusive (incomplete holdout results)\n")
            return HoldoutResult("inconclusive", spend, evidence)
        paired = paired_test(candidate, original)
        status = "inconclusive"
        lower = paired["ci_lo"] if paired else None
        if lower is not None and all(value == leakgate.PASS for value in leak_status.values()):
            status = "supported" if lower > 0 else "keep_seed"
        record(frozen + f"- Mean (0–100, {len(ids)} cases): {mean(no_skill):.2f} no skill, "
               f"{mean(original):.2f} seed, {mean(candidate):.2f} draft\n"
               f"- Draft vs seed: {mean(candidate) - mean(original):+.2f}, 95% paired interval "
               f"[{lower}, {paired['ci_hi'] if paired else None}]\n"
               f"- Outcome: {status}\n")
        return HoldoutResult(status, spend, evidence)
