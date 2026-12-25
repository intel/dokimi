# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Multi-evaluator (LLM Judge Panel) for dokimi.

Design principles:
- Roles are differentiated in BOTH criteria perspective AND weighted aggregate
- LLM outputs only 5 raw scores; Python computes weighted aggregate (reliable)
- reasoning comes FIRST in JSON (chain-of-thought anchors the scores)
- code_quality = 100 when no code present (avoids penalizing text-only answers)
- JSON extracted via regex (robust against leading text from LLM)
- Prompts use __PLACEHOLDER__ substitution (safe from .format() conflicts)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import statistics
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from dokimi.artifacts import save_artifact
from dokimi.eval.grader import GraderUsage, grade, is_pinned, read_scores
from dokimi.eval.judge_sampling import check_judge_sampling
from dokimi.llm import llm_call_with_usage, resolve_model
from dokimi.llm_providers import canonical_provider
from dokimi.metrics.usage import UsageRecord
from dokimi.defaults import DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER
from dokimi.eval.judge import MAX_GROUND_TRUTH_CHARS, clip_ground_truth
from dokimi.eval.question_text import require_question_texts
from dokimi.eval.ask_outcome import (
    ANSWER, ASK, ASK_DIMS, ASK_JUDGE_PROMPT_SHA256, ask_weighted_aggregate, render_ask_prompt,
)
# The panel had no numeric-claims criterion (see `eval/rubric.py`) until it was
# measured against the gate's own `wrong_numbers` degradation (Haiku 4.5, 3
# roles, 60 bases): 0.604 -> 0.792 on Sonnet's answers and 0.590 -> 0.795 on
# Opus's, pooled +25/-8 pairs, McNemar p = 0.0046. `wrong_tools` dipped in both
# runs (0.947 -> 0.895, 0.942 -> 0.904; pooled +5/-10, p = 0.30) — not
# significant, and reported, not hidden.
from dokimi.eval.rubric import (
    NUMERIC_CLAIMS, NUMERIC_INSTRUCTION, NUMERIC_OUTPUT, SCORE_ANCHORS,
    cap_for_wrong_figures,
)
from dokimi.records import BASELINE, CONTEXT, Answer, RecordLike, records

logger = logging.getLogger(__name__)

# ── Score fields & weights ────────────────────────────────────────────────────

SCORE_FIELDS = ("correctness", "completeness", "specificity", "code_quality", "actionability")

# Weights per role — Python computes aggregate, not LLM.
#
# `specificity` is weighted here but not in the single judge (see
# `judge.Judge._STANDARD_WEIGHTS`). That is deliberate and follows from the
# wording: in both prompts the dimension now asks whether the identifiers the
# answer names are CORRECT for the library, not whether the library's name
# appears often. Under the old "is it specific to <library>" wording it was a
# vocabulary counter that rewarded the `wrong_tools` degradation for the
# polished names it kept, which is why the single judge zero-weights it; under
# the new wording it is a sub-measure of correctness, which these roles are
# meant to weigh differently. The panel has no degradation measurement behind
# its weights either way — they have never been validated the way the single
# judge's were.
ROLE_WEIGHTS: Dict[str, Dict[str, float]] = {
    "technical_expert":   {"correctness": 2.0, "completeness": 1.0, "specificity": 1.5, "code_quality": 1.0, "actionability": 1.0},
    "developer_advocate": {"correctness": 1.0, "completeness": 1.0, "specificity": 1.0, "code_quality": 1.5, "actionability": 2.0},
    "doc_reviewer":       {"correctness": 1.0, "completeness": 2.0, "specificity": 1.5, "code_quality": 1.0, "actionability": 1.0},
}

# ── Judge role prompts ────────────────────────────────────────────────────────

_ROLE_INTROS: Dict[str, str] = {
    "technical_expert": (
        "You are a STRICT TECHNICAL EXPERT evaluating a documentation answer.\n"
        "PRIMARY CONCERN: FACTUAL ACCURACY and TECHNICAL DEPTH.\n"
        "- Penalize vague, hand-wavy, or technically incorrect details heavily.\n"
        "- A wrong answer scores ≤ 40 on correctness even if well-written.\n"
        "- Judge 'specificity' harshly: an answer naming identifiers that do not exist in\n"
        "  __LIBRARY__, or belong to a different technology, scores ≤ 30.\n"
        "- For 'completeness': does it address ALL parts of the question?\n"
        "- For 'actionability': as a technical expert, would YOU use this answer?"
    ),
    "developer_advocate": (
        "You are a DEVELOPER ADVOCATE evaluating a documentation answer.\n"
        "PRIMARY CONCERN: PRACTICAL USEFULNESS — would a developer be unblocked right now?\n"
        "- A theoretically correct but hard-to-apply answer scores ≤ 40 on actionability.\n"
        "- Prioritize working code examples and clear step-by-step instructions.\n"
        "- For 'correctness': acceptable if minor inaccuracies don't affect usability.\n"
        "- For 'completeness': enough to get started? Partial answers can score 70+ if actionable."
    ),
    "doc_reviewer": (
        "You are a DOCUMENTATION QUALITY REVIEWER evaluating a documentation answer.\n"
        "PRIMARY CONCERN: COMPLETENESS and FIDELITY TO THE PROVIDED CONTEXT.\n"
        "- An answer ignoring key aspects of the question scores ≤ 40 on completeness.\n"
        "- Check: does the answer stay within the scope of the provided documentation context?\n"
        "- Penalize answers that introduce information NOT present in the context.\n"
        "- For 'specificity': are the __LIBRARY__ APIs it names real and used correctly?"
    ),
}

_PROMPT_TEMPLATE = """\
__ROLE_INTRO__

Library: __LIBRARY__
Question: __QUESTION__
Answer: __ANSWER__
Documentation context: __CONTEXT__
__GROUND_BLOCK__
Rate each dimension 0–100. Use these calibration anchors:
__ANCHORS__

Dimensions to rate:
1. correctness   — Is the answer factually accurate for __LIBRARY__?
__NUMERIC_CLAIMS__
2. completeness  — Does it address ALL parts of the question?
3. specificity   — Do the identifiers it names — APIs, functions, flags, tools —
                   actually belong to __LIBRARY__ and fit this question? Naming
                   __LIBRARY__ often is not specificity; a plausible-looking
                   identifier that is wrong for __LIBRARY__ scores low.
4. code_quality  — Is the code correct, runnable, idiomatic __LIBRARY__ code?
                   IF NO CODE IN THE ANSWER: set code_quality = 100 (not applicable).
5. actionability — Can the user directly apply this to their problem right now?

IMPORTANT: Output ONLY a JSON object. Do NOT wrap in markdown. Do NOT add any text before or after.
__NUMERIC_INSTRUCTION__
Put "numeric_claims" first, then "reasoning":
{__NUMERIC_OUTPUT__ "reasoning": "one sentence: main strength or weakness", "correctness": N, "completeness": N, "specificity": N, "code_quality": N, "actionability": N}
"""

JUDGE_ROLES: Dict[str, str] = {
    role: _PROMPT_TEMPLATE
    .replace("__ROLE_INTRO__", intro)
    .replace("__ANCHORS__", SCORE_ANCHORS)
    .replace("__NUMERIC_CLAIMS__", NUMERIC_CLAIMS)
    .replace("__NUMERIC_INSTRUCTION__", NUMERIC_INSTRUCTION)
    .replace("__NUMERIC_OUTPUT__", NUMERIC_OUTPUT.strip())
    for role, intro in _ROLE_INTROS.items()
}

#: Inserted for a question with a ground-truth passage; the single judge's
#: grounded prompt makes the same contradiction rule.
_GROUND_BLOCK = (
    "Reference (the documentation passage the answer should agree with):\n"
    "__GROUND_TRUTH__\n"
    "A claim the reference contradicts is incorrect, whatever else the answer gets right.\n"
)
_PLACEHOLDER = re.compile(r"__(LIBRARY|QUESTION|ANSWER|CONTEXT|GROUND_TRUTH)__")

DEFAULT_PANEL = ["technical_expert", "developer_advocate", "doc_reviewer"]


#: Panel std above this flags disagreement.
DISAGREEMENT_STD = 15.0


def _aggregation_policy() -> Dict[str, Any]:
    """How votes become a verdict; part of the panel digest, so a change is visible."""
    return {
        "method": "role-weighted mean of valid votes",
        "weights": ROLE_WEIGHTS,
        "quorum": "majority of panelists",
        "spread": "sample stdev, needs two valid votes",
        "disagreement_std": DISAGREEMENT_STD,
    }


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class JudgeVote:
    role: str
    model: str
    provider: str
    scores: Dict[str, float]    # raw scores only (no aggregate — computed by Python)
    reasoning: str
    aggregate: Optional[float] = None   # Python-computed weighted aggregate
    error: Optional[str] = None
    #: The judged score a cap replaced, and the indexes of `numeric_claims`
    #: entries with no readable verdict — the same fields `Judge` records.
    caps: Optional[Dict[str, Any]] = None
    unread_claims: Optional[List[int]] = None
    #: The figures the judge wrote out, as replied. Kept so a cap, or an
    #: `unread_claims` index, can be traced to the figure behind it.
    numeric_claims: Optional[List[Any]] = None
    unsupported_seed: Optional[int] = None
    #: The index in ``JudgePanel.judges`` of the panelist that cast it; not saved in any artifact.
    panelist: Optional[int] = None


@dataclass
class PanelVerdict:
    votes: List[JudgeVote]
    mean_aggregate: Optional[float]
    std_aggregate: Optional[float]
    agreement_score: Optional[float]   # 0–1; 1.0 = perfect agreement
    mean_dimensions: Dict[str, float] = field(default_factory=dict)
    #: Valid votes needed for a verdict (a majority of the panelists); 0 = no rule.
    quorum: int = 0
    grounded: bool = False
    #: ``ask`` when the votes were cast with the ask rubric (its dimensions, its hash).
    expected_outcome: str = ANSWER

    @property
    def valid_votes(self) -> List[JudgeVote]:
        return [v for v in self.votes if v.aggregate is not None]

    @property
    def insufficient_evidence(self) -> bool:
        return len(self.valid_votes) < self.quorum

    @property
    def disagreement_flag(self) -> bool:
        return self.std_aggregate is not None and self.std_aggregate > DISAGREEMENT_STD


@dataclass
class JudgeConfig:
    role: str
    model: str
    provider: str
    temperature: Optional[float] = None
    seed: Optional[int] = None
    unsupported_seed: Optional[int] = field(default=None, init=False)
    #: Which sample of its request this panelist is: 0, or k for the k-th earlier panelist with the same one.
    draw: int = field(default=0, init=False)  # mutation-ok[bump-int,flip-bool]: set by _with_draws
    #: The same for an ask question, whose prompt (the ask rubric) is one for every role.
    ask_draw: int = field(default=0, init=False)  # mutation-ok[bump-int,flip-bool]: set by _with_draws


def _with_draws(configs: List[JudgeConfig]) -> List[JudgeConfig]:
    """Number the panelists that send one request (role, provider, model, sampling) as its samples 0, 1, ...

    Without it they share a response-cache entry, and a rerun replays one reply as all of their votes.
    An ask question sends every role the same prompt, so there the role is not part of the request.
    """
    answer_seen: Counter = Counter()
    ask_seen: Counter = Counter()
    for config in configs:
        sampling = (canonical_provider(config.provider), _cache_model(config), config.temperature, config.seed)
        config.draw, config.ask_draw = answer_seen[(config.role, *sampling)], ask_seen[sampling]
        answer_seen[(config.role, *sampling)] += 1
        ask_seen[sampling] += 1
    return configs


def _cache_model(config: JudgeConfig) -> str:
    """The model name the response cache keys *config*'s request on (``LLM.ask``), so two spellings
    of one route (``openai/x`` and ``openrouter/openai/x`` on OpenRouter) are one request."""
    if canonical_provider(config.provider) == "openai":
        return config.model
    return resolve_model(config.model, config.provider)


def _checked_config(config: JudgeConfig) -> JudgeConfig:
    sent_seed = check_judge_sampling(config.provider, config.model, config.temperature, config.seed)
    checked = replace(config, seed=sent_seed)
    checked.unsupported_seed = config.seed if sent_seed is None and config.seed is not None else config.unsupported_seed
    return checked


# ── Panel ─────────────────────────────────────────────────────────────────────

class JudgePanel:
    """Run multiple LLM judges in parallel and aggregate their verdicts."""

    def __init__(
        self,
        judges: Optional[List[JudgeConfig]] = None,
        default_model: str = DEFAULT_JUDGE_MODEL,
        default_provider: str = DEFAULT_JUDGE_PROVIDER,
        concurrency: int = 6,
        temperature: Optional[float] = None,
        seed: Optional[int] = None,
    ):
        roster = judges or [
            JudgeConfig(role=role, model=default_model, provider=default_provider,
                       temperature=temperature, seed=seed)
            for role in DEFAULT_PANEL
        ]
        self.judges = _with_draws([_checked_config(config) for config in roster])
        self.concurrency = concurrency
        # Every panelist's calls, tokens and dollars: the panel's judge_metrics, as a single judge's.
        self.usage = GraderUsage()
        #: The last batch's verdicts, one list per question that made a judge call: what its exit code reads.
        self.judged: List[List[PanelVerdict]] = []

    @property
    def model(self) -> str:
        """Panel identity, in the slot a single judge's model name occupies.

        ``ArmRunner.build_output`` records ``judge.model``/``judge.provider`` as
        the artifact's judge provenance, and ``replicate_key`` keys on those. A
        panel exposing neither wrote nulls, which made two runs judged by
        *different* panels indistinguishable — and so poolable as replicates.
        Each role is paired with its model, in configured order: the same models
        on swapped roles are a different panel.
        """
        return "panel[" + ",".join(f"{j.role}={j.model}" for j in self.judges) + "]"

    @property
    def prompt_sha256(self) -> str:
        """Digest of what this panel sends and how it combines the votes.

        Covers the role prompts in configured order, the grounding block and its
        ground-truth clip limit (both reach the prompt when a question has a
        reference), each judge's role, provider, model, temperature and seed, and
        the aggregation policy. The name is kept because saved artifacts already
        store it.
        """
        config = {
            "prompts": [JUDGE_ROLES.get(j.role, JUDGE_ROLES["technical_expert"]) for j in self.judges],
            "ground_block": _GROUND_BLOCK,
            "ground_truth_max_chars": MAX_GROUND_TRUTH_CHARS,
            "judges": [{"role": j.role, "provider": j.provider, "model": j.model,
                        "temperature": j.temperature, "seed": j.seed} for j in self.judges],
            "aggregation": _aggregation_policy(),
        }
        text = json.dumps(config, sort_keys=True)
        return "sha256:" + hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()

    @property
    def temperature(self) -> Optional[float]:
        """The judges' shared temperature, or None when they differ or none is pinned."""
        temps = {j.temperature for j in self.judges}
        return temps.pop() if len(temps) == 1 else None

    @property
    def provider(self) -> str:
        providers = sorted({j.provider for j in self.judges})
        return providers[0] if len(providers) == 1 else "mixed:" + ",".join(providers)

    def usage_metrics(self) -> Dict[str, Any]:
        """The ``judge_metrics`` block: every panelist's calls, tokens and dollars (:meth:`GraderUsage.metrics`)."""
        return self.usage.metrics()

    def _build_prompt(self, role: str, question: str, answer: str,
                      library_name: str, context: str,
                      ground_truth: Optional[str] = None, expected_outcome: str = ANSWER) -> str:
        if expected_outcome == ASK:  # every role asks the same question of the reply: the ask rubric
            return render_ask_prompt(question, answer, context or "(No documentation provided)", library_name)
        template = JUDGE_ROLES.get(role, JUDGE_ROLES["technical_expert"])
        template = template.replace("__GROUND_BLOCK__", _GROUND_BLOCK if ground_truth else "")
        values = {
            "LIBRARY": library_name, "QUESTION": question, "ANSWER": answer,
            "CONTEXT": context or "(No documentation provided)",
            "GROUND_TRUTH": clip_ground_truth(ground_truth),
        }
        # One pass: text put in for one placeholder is never scanned for another,
        # so a question or answer that names a placeholder stays what it is.
        return _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)

    @staticmethod
    def _compute_aggregate(role: str, scores: Dict[str, float]) -> float:
        """Compute weighted aggregate in Python — never trust LLM to do math."""
        weights = ROLE_WEIGHTS.get(role, {k: 1.0 for k in SCORE_FIELDS})
        total_weight = sum(weights.values())
        weighted_sum = sum(scores.get(k, 0.0) * weights.get(k, 1.0) for k in SCORE_FIELDS)
        return round(weighted_sum / total_weight, 1)

    def _call_judge(self, config: JudgeConfig, question: str, answer: str,
                    library_name: str, context: str,
                    ground_truth: Optional[str] = None, expected_outcome: str = ANSWER) -> JudgeVote:
        prompt = self._build_prompt(config.role, question, answer, library_name, context,
                                    ground_truth, expected_outcome)
        asking = expected_outcome == ASK
        dims = ASK_DIMS if asking else SCORE_FIELDS

        def parse(raw: str) -> "tuple[Dict[str, Any], Dict[str, float]]":
            data = read_scores(raw, dims, dims)
            return data, {k: data[k] for k in dims}

        def send(text: str, *, draw: int, cache_if: Callable[[str], bool]) -> Tuple[str, UsageRecord]:
            return llm_call_with_usage(text, model=config.model, provider=config.provider,
                                       temperature=config.temperature, seed=config.seed,
                                       draw=draw, cache_if=cache_if)

        try:
            # An unparseable reply is redrawn, as the single judge's is, rather than losing this role's vote.
            data, scores = grade(send, prompt, parse, pinned=is_pinned(config.temperature, config.seed),
                                 usage=self.usage, label=f"Judge '{config.role}' reply",
                                 draw=config.ask_draw if asking else config.draw)
            if asking:  # no figures to check in a clarifying question; the ask aggregate is Python's
                return JudgeVote(
                    role=config.role, model=config.model, provider=config.provider,
                    scores=scores, reasoning=str(data.get("reasoning", "")),
                    aggregate=ask_weighted_aggregate(scores),
                    unsupported_seed=config.unsupported_seed,
                )
            # Hold the prompt's wrong-figure cap in Python, with the single
            # judge's own rule, so the two cannot disagree about what it means.
            capped: Dict[str, Any] = {"correctness": scores["correctness"],
                                      "numeric_claims": data.get("numeric_claims")}
            cap_for_wrong_figures(capped)
            scores["correctness"] = capped["correctness"]
            # Python computes aggregate (ignores any aggregate LLM might have returned)
            agg = self._compute_aggregate(config.role, scores) if scores else None
            return JudgeVote(
                role=config.role, model=config.model, provider=config.provider,
                scores=scores, reasoning=str(data.get("reasoning", "")), aggregate=agg,
                caps=capped.get("caps"), unread_claims=capped.get("unread_claims"),
                numeric_claims=claims if isinstance(claims := data.get("numeric_claims"), list) else None,
                unsupported_seed=config.unsupported_seed,
            )
        except Exception as exc:  # noqa: BLE001 - logged; the vote carries the error and drops out
            logger.warning(f"Judge '{config.role}' ({config.model}) failed: {exc}")
            return JudgeVote(
                role=config.role, model=config.model, provider=config.provider,
                scores={}, reasoning="", error=str(exc), unsupported_seed=config.unsupported_seed,
            )

    def score_answer(
        self,
        library_name: str,
        question: str,
        answer: str,
        context: str = "(No documentation retrieved)",
        ground_truth: Optional[str] = None,
        expected_outcome: str = ANSWER,
    ) -> Dict[str, Any]:
        """Score one answer, shaped like :meth:`Judge.score_answer`.

        Lets a panel stand in wherever a single ``Judge`` is expected — notably
        ``ArmRunner.judge``, which reaches for ``score_answer`` and previously
        made panels unusable from the arms track. ``aggregate`` carries the
        panel mean so existing readers need no change; the panel-only fields
        (spread, agreement, per-role votes) are added alongside, and are the
        reason to prefer a panel: they expose grader disagreement that a single
        judge cannot report.

        ``ground_truth`` is the question's reference passage; every role prompt
        carries it when given, as the single judge's grounded prompt does.
        """
        verdict = self.evaluate(
            question=question, answer=answer,
            library_name=library_name, context=context, ground_truth=ground_truth,
            expected_outcome=expected_outcome,
        )
        out: Dict[str, Any] = dict(verdict.mean_dimensions)
        out["aggregate"] = verdict.mean_aggregate
        out["panel"] = {
            "n_judges": len(verdict.votes),
            "n_valid": len(verdict.valid_votes),
            "quorum": verdict.quorum,
            "insufficient_evidence": verdict.insufficient_evidence,
            "grounded": verdict.grounded,
            "std_aggregate": verdict.std_aggregate,
            "agreement_score": verdict.agreement_score,
            "disagreement_flag": verdict.disagreement_flag,
            "votes": [
                {"role": v.role, "model": v.model, "provider": v.provider,
                 "aggregate": v.aggregate, "error": v.error, **_vote_fields(v)}
                for v in verdict.votes
            ],
        }
        if verdict.expected_outcome == ASK:
            out["expected_outcome"] = ASK
            out["judge_prompt_sha256"] = ASK_JUDGE_PROMPT_SHA256
        error = _verdict_error(verdict)
        if error:
            out["error"] = error
        return out

    def evaluate(self, question: str, answer: str, library_name: str,
                 context: str = "", ground_truth: Optional[str] = None,
                 expected_outcome: str = ANSWER) -> PanelVerdict:
        votes: List[JudgeVote] = []
        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            futures = {
                pool.submit(self._call_judge, cfg, question, answer, library_name, context,
                            ground_truth, expected_outcome): index
                for index, cfg in enumerate(self.judges)
            }
            for future in as_completed(futures):
                votes.append(replace(future.result(), panelist=futures[future]))
        # The ask prompt carries no ground truth, so an ask verdict is never grounded.
        grounded = bool(ground_truth) and expected_outcome != ASK
        return self._aggregate(votes, grounded=grounded, expected_outcome=expected_outcome)

    def _aggregate(self, votes: List[JudgeVote], grounded: bool = False,
                   expected_outcome: str = ANSWER) -> PanelVerdict:
        # One vote per panelist, errors included; a verdict needs a majority of
        # valid votes, else insufficient evidence.
        quorum = len(votes) // 2 + 1
        valid = [v for v in votes if v.aggregate is not None]
        if len(valid) < quorum:
            return PanelVerdict(votes=votes, mean_aggregate=None, std_aggregate=None,
                                agreement_score=None, quorum=quorum, grounded=grounded,
                                expected_outcome=expected_outcome)
        aggs = [v.aggregate for v in valid if v.aggregate is not None]
        mean_agg = round(statistics.mean(aggs), 1)
        # One vote has no spread to measure: report none, not a perfect agreement.
        std_agg = round(statistics.stdev(aggs), 1) if len(aggs) > 1 else None
        agreement = round(max(0.0, 1.0 - std_agg / 50.0), 3) if std_agg is not None else None
        mean_dims: Dict[str, float] = {}
        for dim in (ASK_DIMS if expected_outcome == ASK else SCORE_FIELDS):
            vals = [v.scores[dim] for v in valid if dim in v.scores]
            if vals:
                mean_dims[dim] = round(statistics.mean(vals), 1)
        return PanelVerdict(votes=votes, mean_aggregate=mean_agg,
                            std_aggregate=std_agg, agreement_score=agreement,
                            mean_dimensions=mean_dims, quorum=quorum, grounded=grounded,
                            expected_outcome=expected_outcome)

    def _score_answer_entry(self, answer: Optional[Answer], question: str,
                            library_name: str,
                            ground_truth: Optional[str] = None,
                            expected_outcome: str = ANSWER) -> Optional[PanelVerdict]:
        if answer is None or not answer.text:
            return None
        # answers.v1 keeps only each doc's 200-char ``snippet``; the full text the
        # answerer was given is not persisted. That is also what the single judge
        # shows (``Judge._format_context``), so both judges see the same material.
        ctx = "\n".join(answer.context)
        return self.evaluate(question, answer.text, library_name, ctx,
                             ground_truth=ground_truth, expected_outcome=expected_outcome)

    def evaluate_answers(self, answers: List[RecordLike], library_name: str,
                         output_path: Optional[Path] = None,
                         limit: Optional[int] = None,
                         run_metadata: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if limit:
            answers = answers[:limit]
        self.usage.reset()  # the artifact's judge_metrics are this batch's, not every earlier one's too
        self.judged = []
        results = []
        n = len(answers)
        recs = records(answers, source="answers", kind="answers")
        require_question_texts(r.raw for r in recs)  # before any judge call: refuse, do not grade against ""
        for i, rec in enumerate(recs, 1):
            q_id = rec.question_id
            question = rec.question_text
            print(f"[{i}/{n}] Panel: {q_id}…", flush=True)
            with_v = self._score_answer_entry(rec.answer(CONTEXT), question, library_name,
                                              rec.ground_truth, rec.expected_outcome)
            without_v = self._score_answer_entry(rec.answer(BASELINE), question, library_name,
                                                 rec.ground_truth, rec.expected_outcome)
            if verdicts := [v for v in (with_v, without_v) if v is not None]:
                self.judged.append(verdicts)
            delta = None
            if (with_v and with_v.mean_aggregate is not None
                    and without_v and without_v.mean_aggregate is not None):
                delta = round(with_v.mean_aggregate - without_v.mean_aggregate, 1)
            results.append({
                "question_id": q_id,
                "question": question,
                "panel_size": len(self.judges),
                "with_docs": _verdict_to_dict(with_v),
                "without_docs": _verdict_to_dict(without_v),
                "delta": delta,
                "retrieval_hit": rec.retrieval_hit,
                "expected_outcome": rec.expected_outcome,
            })
            if output_path:
                _save_incremental(results, output_path, library_name, self, run_metadata)
        return results


# ── Helpers ───────────────────────────────────────────────────────────────────

def _vote_fields(vote: JudgeVote) -> Dict[str, Any]:
    """Optional evidence about the vote's figure check and sampling.

    An empty `numeric_claims` is kept, as the single judge keeps it: a check
    that found no figures is not the same as no check.
    """
    fields: Dict[str, Any] = {}
    if vote.numeric_claims is not None:
        fields["numeric_claims"] = vote.numeric_claims
    if vote.caps:
        fields["caps"] = vote.caps
    if vote.unread_claims:
        fields["unread_claims"] = vote.unread_claims
    if vote.unsupported_seed is not None:
        fields.update(seed=None, seed_requested=vote.unsupported_seed, seed_status="unsupported")
    return fields


def _verdict_error(v: PanelVerdict) -> Optional[str]:
    """Why the verdict has no score, in the words both the summary and the artifact use."""
    if not v.valid_votes:
        return "all panel judges failed"
    if v.insufficient_evidence:
        return (f"insufficient evidence: {len(v.valid_votes)} of "
                f"{len(v.votes)} panelists valid, quorum is {v.quorum}")
    return None


def _verdict_to_dict(v: Optional[PanelVerdict]) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    out: Dict[str, Any] = {
        "aggregate": v.mean_aggregate,
        "std": v.std_aggregate,
        "agreement_score": v.agreement_score,
        "disagreement_flag": v.disagreement_flag,
        "quorum": v.quorum,
        "insufficient_evidence": v.insufficient_evidence,
        "grounded": v.grounded,
        "dimensions": v.mean_dimensions,
        "votes": [
            {"role": vt.role, "model": vt.model, "aggregate": vt.aggregate,
             "scores": vt.scores, "reasoning": vt.reasoning, "error": vt.error,
             **_vote_fields(vt)}
            for vt in v.votes
        ],
    }
    if v.expected_outcome == ASK:
        out["expected_outcome"] = ASK
        out["judge_prompt_sha256"] = ASK_JUDGE_PROMPT_SHA256
    # A cell with no score carries its reason, as score_answer's does, so readers that count Score.error see it.
    error = _verdict_error(v)
    if error:
        out["error"] = error
    return out


def _save_incremental(results: List[Dict], path: Path, library_name: str,
                      panel: JudgePanel, run_metadata: Optional[Dict[str, Any]] = None) -> None:
    output: Dict[str, Any] = {
        "evaluated_at": _timestamp(),
        "judge_model": f"panel({len(panel.judges)})",
        "judge_temperature": panel.temperature,
        "panel_config": {
            "size": len(panel.judges),
            "roles": [j.role for j in panel.judges],
            "models": [f"{j.provider}/{j.model}" for j in panel.judges],
            "prompt_sha256": panel.prompt_sha256,
        },
        "library_name": library_name,
        "total_evaluations": len(results),
        "evaluations": results,
    }
    if resolved := panel.usage.resolved_models():
        output["judge_resolved_models"] = resolved
    output["judge_metrics"] = panel.usage_metrics()
    if run_metadata:
        output["run_metadata"] = run_metadata
    # Through save_artifact: the eval.v1 stamp, the run envelope, and a schema check on every save.
    save_artifact("eval", output, path)


def _timestamp() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
