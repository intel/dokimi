# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Use Dokimi's judged skill arms as GEPA's evaluation callback."""

from __future__ import annotations

import importlib
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from dokimi import records
from dokimi.digest import digest_text
from dokimi.eval.arms_run import ArmsRunConfig, run_arms
from dokimi.eval.question_text import require_question_text
from dokimi.external import skillopt
from dokimi.files import InputError
from dokimi.llm import LLM
from dokimi.questions.artifact import load_questions
from dokimi.skills.loader import Skill, load_skill
from dokimi.spend import Spend

_GEPA_VERSION = "0.1.4"


@dataclass(frozen=True)
class SearchConfig:
    train: Path
    validation: Path
    arms: ArmsRunConfig
    max_evals: int
    max_proposals: int
    max_examples: int
    edit_budget: int
    skillopt_python: Path | None = None


def _examples(path: Path, flag: str) -> dict[str, dict]:
    questions = load_questions(path, flag=flag).questions
    result: dict[str, dict] = {}
    for index, question in enumerate(questions):
        identifier = str(records.question_id(question))
        if identifier in result:
            raise InputError(f"{flag} uses duplicate question ID {identifier!r}")
        require_question_text(question, index)
        result[identifier] = question
    if not result:
        raise InputError(f"{flag} must contain at least one question")
    return result


def _texts(questions: dict[str, dict]) -> set[str]:
    return {" ".join(require_question_text(q, i).lower().split()) for i, q in enumerate(questions.values())}


def _spend(metrics: dict, calls: str, known: str, dollars: str) -> Spend:
    return Spend(
        calls=metrics[calls], replayed_calls=metrics.get("replayed_calls", 0),
        unpriced_calls=metrics[calls] - metrics[known],
        prompt_tokens=metrics["prompt_tokens"], completion_tokens=metrics["completion_tokens"],
        total_tokens=metrics["total_tokens"], spent_usd=metrics[dollars] or 0,
    )


class _Evaluator:
    def __init__(self, skill: Skill, seed: str, config: ArmsRunConfig,
                 questions: dict[str, dict], train_ids: set[str]) -> None:
        self.skill = skill
        self.seed = seed
        self.config = replace(config, baseline_arm=f"skill:{skill.name}")
        self.questions = questions
        self.train_ids = train_ids
        self.spend = Spend()

    def _evaluate(self, body: str, identifiers: list[str]) -> dict[str, skillopt.Example]:
        with TemporaryDirectory(prefix="dokimi-gepa-") as temp:
            bundle = Path(temp) / self.skill.name
            candidate = skillopt._candidate_text(self.seed, self.skill.body, body)
            skillopt.write_bundle(bundle, self.skill, candidate)
            raw = run_arms(self.config, [f"skill:{bundle}"], [self.questions[key] for key in identifiers])
            context_hash = digest_text(load_skill(bundle).as_context())
        arm = f"skill:{self.skill.name}"
        rows = {}
        for row in records.read(raw):
            example = skillopt._example(row, arm, context_hash, include_passing=True)
            assert example is not None
            rows[str(row.key)] = example
        if set(rows) != set(identifiers):
            raise InputError("GEPA evaluation returned incomplete question scores")
        self.spend += _spend(raw["cost_summary"][arm], "total_llm_calls", "cost_known_n", "total_cost_usd")
        self.spend += _spend(raw["judge_metrics"], "calls", "cost_known_calls", "cost_usd")
        return rows

    def __call__(self, pairs: list[tuple[str, str]]) -> list[tuple[float, dict]]:
        grouped: dict[str, dict[str, None]] = defaultdict(dict)
        for body, identifier in pairs:
            grouped[body][identifier] = None
        scored: dict[tuple[str, str], tuple[float, dict]] = {}
        for body, ids in grouped.items():
            try:
                skillopt.validate_body(body)
            except InputError:
                scored.update({(body, key): (-1.0, {}) for key in ids})
                continue
            for key, example in self._evaluate(body, list(ids)).items():
                side_info = {"dokimi": example} if key in self.train_ids else {}
                scored[body, key] = (example["score"] / 100, side_info)
        return [scored[pair] for pair in pairs]


def _gepa():
    try:
        return importlib.import_module("gepa").optimize_anything
    except ModuleNotFoundError as exc:
        raise InputError(f"Install GEPA with `python -m pip install gepa=={_GEPA_VERSION}` "
                         "in the Dokimi environment") from exc


def search(skill_path: Path, out: Path, model: LLM, config: SearchConfig) -> tuple[bool, Spend]:
    """Run native or SkillOpt-powered GEPA search and return a validation-selected draft."""
    skillopt._validate_limits(config.max_examples, config.edit_budget)
    skill, seed = skillopt._load_seed(skill_path, out)
    train = _examples(config.train, "--train-questions")
    validation = _examples(config.validation, "--validation-questions")
    if train.keys() & validation.keys() or _texts(train) & _texts(validation):
        raise InputError("GEPA training and validation questions must be disjoint by ID and text")
    if config.max_evals < len(validation) + 2 * min(config.max_examples, len(train)):
        raise InputError("--max-evals must cover seed validation and two training minibatches")
    gepa = _gepa()
    evaluator = _Evaluator(skill, seed, config.arms, train | validation, set(train))
    spend = Spend()

    def reflect(prompt: str) -> str:
        reply = model.complete(prompt)
        if not reply.text or reply.truncated:
            raise InputError("GEPA reflection returned an empty or truncated reply")
        spend.add(reply.usage)
        return reply.text

    def patch(candidate, dataset, components):
        python = config.skillopt_python
        assert python is not None
        component, = components
        body = candidate[component]
        failures = [item["dokimi"] for item in dataset[component]
                    if item["dokimi"]["score"] < skillopt._PASS_SCORE]
        if not failures:
            return {component: body}
        failures.sort(key=lambda example: (example["score"], example["id"]))
        updated, _, usage = skillopt._reflect(
            python, model, body, failures, config.edit_budget,
        )
        spend.add(usage)
        return {component: updated}

    reflection = gepa.ReflectionConfig(
        reflection_lm=reflect,
        reflection_minibatch_size=config.max_examples,
        custom_candidate_proposer=patch if config.skillopt_python is not None else None,
    )
    engine = gepa.EngineConfig(max_metric_calls=config.max_evals, max_candidate_proposals=config.max_proposals,
                               parallel=False, cache_evaluation=True, track_best_outputs=False)
    result = gepa.optimize_anything(
        seed_candidate=skill.body, batch_evaluator=evaluator, dataset=list(train), valset=list(validation),
        objective="Improve the Markdown body of an agent skill for new questions.",
        background="Return the skill body. Preserve the skill's purpose. Training questions are examples "
                   "of general problems. Technical claims should be grounded in the evidence.",
        config=gepa.GEPAConfig(engine=engine, reflection=reflection),
    )
    body = result.best_candidate
    if not isinstance(body, str):
        raise InputError("GEPA returned an invalid skill body")
    skillopt.validate_body(body)
    mode = "hybrid" if config.skillopt_python is not None else "gepa"
    totals = spend + evaluator.spend
    report = (
        f"# {mode} proposal for {skill.name}\n\n"
        f"- Outcome: {'seed retained' if body == skill.body else 'candidate'}\n"
        f"- Models: `{config.arms.provider}/{config.arms.model}` answerer, "
        f"`{config.arms.judge_provider}/{config.arms.judge_model}` judge, `{model.provider}/{model.model}` optimizer\n"
        f"- Seed SKILL.md SHA-256: `{digest_text(seed)}`\n"
        f"- Train question IDs: `{json.dumps(list(train))}`\n"
        f"- Validation question IDs: `{json.dumps(list(validation))}`\n"
        f"- Validation mean (0–100): {100 * result.val_aggregate_scores[0]:.2f} seed, "
        f"{100 * result.val_aggregate_scores[result.best_idx]:.2f} selected\n"
        f"- Evaluations: {result.total_metric_calls} (GEPA stop threshold {config.max_evals})\n"
        f"- Validated candidates including seed: {len(result.candidates)}\n"
        f"- Calls: {spend.calls} optimizer, {evaluator.spend.calls} evaluator\n"
        f"- Recorded tokens: {spend.total_tokens} optimizer, {evaluator.spend.total_tokens} evaluator\n"
        f"- Optimization cost USD: {totals.usd if totals.usd is not None else 'unknown'}\n"
    )
    try:
        return skillopt._write(out, skill, seed, body, report), totals
    except (OSError, UnicodeEncodeError) as exc:
        raise InputError(f"Cannot write proposal to {out}: {exc}") from exc
