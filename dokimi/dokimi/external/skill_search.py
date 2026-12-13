# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Use Dokimi's judged skill arms as GEPA's evaluation callback."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory

from dokimi import records
from dokimi.digest import digest_text
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.external import skillopt
from dokimi.external.skill_arms import prepare, run_arms
from dokimi.external.skill_holdout import load_examples, proposal_references, question_texts, require_disjoint, run_spend
from dokimi.files import InputError
from dokimi.llm import LLM
from dokimi.novelty.routing_stop import is_run_wide
from dokimi.skills.loader import Skill, load_skill
from dokimi.spend import Spend

_GEPA_VERSION = "0.1.4"
_LOG = logging.getLogger(__name__)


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


class _SearchStopped(RuntimeError):
    """The answerer stopped the whole arms run."""


class _Evaluator:
    def __init__(self, skill: Skill, seed: str, config: ArmsRunConfig,
                 questions: dict[str, dict], train_ids: set[str]) -> None:
        self.skill = skill
        self.seed = seed
        self.config = replace(config, baseline_arm=f"skill:{skill.name}")
        self.questions = {key: proposal_references(q, config.grounded_from_topics) for key, q in questions.items()}
        self.train_ids = train_ids
        self.spend = Spend()
        self.evaluated_cells = 0
        self.failed_cells = 0
        self.rejections: dict[str, str] = {}
        self.stop: str | None = None

    def note_failure(self, exc: Exception, reason: str, *, setup: bool = False) -> None:
        """Stop the search on an optimizer error every later proposal would meet too."""
        if is_run_wide(exc) or (setup and isinstance(exc, InputError)):
            self.stop = reason

    def _evaluate(self, body: str, identifiers: list[str]) -> dict[str, skillopt.Example]:
        with TemporaryDirectory(prefix="dokimi-gepa-") as temp:
            bundle = Path(temp) / self.skill.name
            candidate = skillopt._candidate_text(self.seed, self.skill.body, body)
            skillopt.write_bundle(bundle, self.skill, candidate)
            raw = run_arms(self.config, [f"skill:{bundle}"], [self.questions[key] for key in identifiers])
            self.spend += run_spend(raw)
            if terminated := raw.get("terminated"):
                raise _SearchStopped(terminated["reason"])
            context_hash = digest_text(load_skill(bundle).as_context())
        arm = f"skill:{self.skill.name}"
        rows: dict[str, skillopt.Example] = {}
        for row in records.read(raw):
            try:
                rows[row.key] = skillopt._example(row, arm, context_hash)
            except skillopt.FailedEvaluation as exc:
                self.failed_cells += 1
                answer = row.answer(arm)
                rows[row.key] = {"id": row.key, "question": row.question_text, "answer": (answer and answer.text) or "",
                                 "feedback": str(exc), "score": 0}
        if set(rows) != set(identifiers):
            raise InputError("GEPA evaluation returned incomplete question scores")
        self.evaluated_cells += len(rows)
        return rows

    def __call__(self, pairs: list[tuple[str, str]]) -> list[tuple[float, dict]]:
        if self.stop is not None:
            raise _SearchStopped(self.stop)
        grouped: dict[str, dict[str, None]] = defaultdict(dict)
        for body, identifier in pairs:
            grouped[body][identifier] = None
        scored: dict[tuple[str, str], tuple[float, dict]] = {}
        for body, ids in grouped.items():
            try:
                skillopt.validate_body(body, original=self.skill.body)
            except InputError as exc:
                self.rejections.setdefault(body, str(exc))
                scored.update({(body, key): (-1.0, {}) for key in ids})
                continue
            for key, example in self._evaluate(body, list(ids)).items():
                side_info = {"dokimi": example} if key in self.train_ids else {}
                scored[body, key] = (example["score"] / 100, side_info)
        return [scored[pair] for pair in pairs]


def _gepa():
    install = "Run `python -m pip install 'dokimi[gepa]'` in the Dokimi environment."
    try:
        installed = version("gepa")
    except PackageNotFoundError as exc:
        raise InputError(f"This search engine requires GEPA. {install}") from exc
    if installed != _GEPA_VERSION:
        raise InputError(f"Found GEPA {installed}, but this search engine requires {_GEPA_VERSION}. {install}")
    try:
        from gepa import optimize_anything
    except ImportError as exc:
        raise InputError(f"Cannot load GEPA {installed} ({exc}). {install}") from exc
    return optimize_anything


def _reflection_config(gepa, config: SearchConfig, model: LLM, evaluator: _Evaluator,
                       spend: Spend, rejected_proposals: list[str]):
    def reflect(prompt: str) -> str:
        try:
            reply = model.complete(prompt)
        except Exception as exc:  # noqa: BLE001 - GEPA would swallow callback errors without recording them
            _LOG.exception("GEPA optimizer call failed")
            reason = f"Optimizer failed ({type(exc).__name__}): {exc}"
            evaluator.note_failure(exc, reason)
        else:
            spend.add(reply.usage)
            if not reply.truncated and reply.text and reply.text.strip():
                return reply.text
            reason = "Optimizer reply was empty or truncated; check --max-output-tokens"
        rejected_proposals.append(reason)
        evaluator.rejections.setdefault("", reason)
        # GEPA's reflector extracts an empty body, which the evaluator rejects.
        return ""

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
        try:
            updated, _, usage = skillopt._reflect(python, model, body, failures, config.edit_budget)
        except skillopt.UnusableProposal as exc:
            updated, usage = body, exc.usage
            rejected_proposals.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - GEPA would swallow callback errors without recording them
            _LOG.exception("SkillOpt proposal failed inside GEPA")
            rejected_proposals.append(f"SkillOpt proposal failed ({type(exc).__name__}): {exc}")
            evaluator.note_failure(exc, rejected_proposals[-1], setup=True)  # --engine skillopt refuses these too
            return {component: body}
        spend.add(usage)
        return {component: updated}

    return gepa.ReflectionConfig(
        reflection_lm=reflect,
        reflection_minibatch_size=config.max_examples,
        custom_candidate_proposer=patch if config.skillopt_python is not None else None,
    )


def search(skill_path: Path, out: Path, model: LLM, config: SearchConfig, *,
           check_training: Callable[[dict[str, str]], None] | None = None) -> skillopt.ProposalResult:
    """Run native or SkillOpt-powered GEPA search and return a validation-selected draft."""
    skillopt._validate_limits(config.max_examples, config.edit_budget)
    if config.skillopt_python is not None and which(str(config.skillopt_python.absolute())) is None:
        raise InputError(f"Cannot start --skillopt-python: {config.skillopt_python}")
    skill, seed = skillopt._load_seed(skill_path, out)
    train = load_examples(config.train, "--train-questions")
    validation = load_examples(config.validation, "--validation-questions")
    train_texts, validation_texts = question_texts(train), question_texts(validation)
    require_disjoint(train_texts, validation_texts, "GEPA training and validation questions")
    if check_training is not None:
        check_training(train_texts | validation_texts)
    if config.max_evals < len(validation) + 2 * min(config.max_examples, len(train)):
        raise InputError("--max-evals must cover seed validation and two training minibatches")
    evaluator = _Evaluator(skill, seed, config.arms, train | validation, set(train))
    prepare(evaluator.config, [f"skill:{skill.path}"], list(evaluator.questions.values()))
    gepa = _gepa()
    spend = Spend()
    rejected_proposals: list[str] = []
    reflection = _reflection_config(gepa, config, model, evaluator, spend, rejected_proposals)
    engine = gepa.EngineConfig(max_metric_calls=config.max_evals, max_candidate_proposals=config.max_proposals,
                               parallel=False, cache_evaluation=True, track_best_outputs=False)
    stop_reason = None
    try:
        result = gepa.optimize_anything(
            seed_candidate=skill.body, batch_evaluator=evaluator, dataset=list(train), valset=list(validation),
            objective="Improve the Markdown body of an agent skill for new questions.",
            background="Return the skill body. Preserve the skill's purpose. Training questions are examples "
                       "of general problems. Technical claims should be grounded in the evidence. "
                       + skillopt.BODY_BUDGET_GUIDANCE,
            config=gepa.GEPAConfig(engine=engine, reflection=reflection),
        )
        if evaluator.stop is not None:  # GEPA swallows callback errors; a last-proposal stop lands here
            raise _SearchStopped(evaluator.stop)
    except _SearchStopped as exc:
        stop_reason = str(exc)
        outcome = "search stopped"
        candidate, selection = seed, f"- Stop reason: {stop_reason}\n"
    else:
        body = result.best_candidate
        if not isinstance(body, str):
            raise InputError("GEPA returned an invalid skill body")
        skillopt.validate_body(body, original=skill.body)
        candidate = skillopt._candidate_text(seed, skill.body, body)
        outcome = "seed retained" if candidate == seed else "candidate"
        selection = (
            f"- Validation mean (0–100): {100 * result.val_aggregate_scores[0]:.2f} seed, "
            f"{100 * result.val_aggregate_scores[result.best_idx]:.2f} selected\n"
            f"- Evaluations: {result.total_metric_calls} (GEPA stop threshold {config.max_evals})\n"
            f"- Validated candidates including seed: {len(result.candidates)}\n"
        )
    mode = "hybrid" if config.skillopt_python is not None else "gepa"
    reported = set(rejected_proposals)
    rejections = (*rejected_proposals, *(reason for reason in evaluator.rejections.values() if reason not in reported))
    hybrid_report = f"- Rejected SkillOpt proposals: {len(rejected_proposals)}\n" if mode == "hybrid" else ""
    totals = spend + evaluator.spend
    report = (
        f"# {mode} proposal for {skill.name}\n\n"
        f"- Outcome: {outcome}\n"
        f"- Models: `{config.arms.provider}/{config.arms.model}` answerer, "
        f"`{config.arms.judge_provider}/{config.arms.judge_model}` judge, `{model.provider}/{model.model}` optimizer\n"
        f"- Seed SKILL.md SHA-256: `{digest_text(seed)}`\n"
        f"- Train question IDs: `{json.dumps(list(train))}`\n"
        f"- Validation question IDs: `{json.dumps(list(validation))}`\n"
        f"{selection}"
        f"- Failed cells: {evaluator.failed_cells} of {evaluator.evaluated_cells} "
        "evaluated training and validation cells (scored as zero)\n"
        f"{hybrid_report}"
        f"{skillopt.rejection_report(rejections)}"
        f"- Calls: {spend.calls} optimizer, {evaluator.spend.calls} evaluator\n"
        f"- Recorded tokens: {spend.total_tokens} optimizer, {evaluator.spend.total_tokens} evaluator\n"
        f"- Optimization cost USD: {totals.usd if totals.usd is not None else 'unknown'}\n"
    )
    try:
        changed = skillopt._write(out, skill, seed, candidate, report)
    except (OSError, UnicodeEncodeError) as exc:
        raise InputError(f"Cannot write proposal to {out}: {exc}") from exc
    return skillopt.ProposalResult(changed, totals, rejections, stop_reason)
