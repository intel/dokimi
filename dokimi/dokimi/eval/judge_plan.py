# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The paid calls of the judge leaves, planned with no judge client: ``--dry-run`` and the ``--max-usd`` refusal
for ``eval score pointwise``, ``eval score checklist``, ``eval score pairwise``, ``eval judge wording`` and
``eval judge validate``.

Validity and wording run ``build_validity_pairs`` and ``evaluate_pairs`` with a recording scorer. Pointwise
builds its own list of prompts using the scorer's side selection (``judged_sides``) and the same prompt
formatters. The judge is not built: its constructor builds a model client, and a plan must make none.
"""

from __future__ import annotations

import sys
from typing import Any, Iterable, Mapping, Optional, Sequence

from dokimi.eval.ask_outcome import ASK, render_ask_prompt
from dokimi.eval.judge import JUDGE_PROMPT, judge_prompt, judged_sides
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.records import BASELINE, CONTEXT, Record, records
from dokimi.spend_preview import cap_refusal, estimate_line, price_calls
from dokimi.eval.question_text import require_question_texts

#: What the judge is assumed to reply: a JSON object of five scores and a short reasoning. An assumption, printed
#: as part of the estimate's reply tokens.
JUDGE_REPLY_TOKENS = 400

#: The context a judge call gets when the pair carries none: the default of ``Judge.score_answer``.
NO_CONTEXT = "(No documentation retrieved)"


class _RecordingScorer:
    """Stands in for the judge: records each call's arguments and scores nothing. No model is called."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    def __call__(self, library: str, question: str, answer: str, context: Optional[str] = None) -> float:
        self.calls.append((library, question, answer, NO_CONTEXT if context is None else context))
        return 0.0


def pointwise_prompts(answers: Sequence[Record], library: str, judge_placeholder: bool) -> list[str]:
    """The prompts `eval score pointwise` sends: one per judged side of each answer pair, the same sides and the
    same text ``Judge.evaluate_answers`` builds."""
    from dokimi.eval.judge import Judge

    recs = records(answers, source="answers", kind="answers")
    require_question_texts(r.raw for r in recs)
    prompts: list[str] = []
    for answer in recs:
        with_docs, without_docs = judged_sides(answer, judge_placeholder)
        outcome = answer.expected_outcome
        context_answer = answer.answer(CONTEXT)
        baseline_answer = answer.answer(BASELINE)
        sides = []
        if with_docs and context_answer is not None and context_answer.text:
            sides.append((context_answer.text, Judge._format_context(context_answer.context)))
        if without_docs and baseline_answer is not None and baseline_answer.text:
            sides.append((baseline_answer.text, "(No documentation provided)"))
        for text, context in sides:
            if outcome == ASK:
                prompts.append(render_ask_prompt(answer.question_text, text, context, library))
            else:
                prompts.append(judge_prompt(library, answer.question_text, text, context,
                                            ground_truth=answer.ground_truth))
    return prompts


def _validity_calls(answers: Sequence[Any], *, n_bases: int, seed: int, variants: Sequence[str], library: str,
                    store: Any = None, base_flag: str = "--bases") -> list[tuple[str, str, str, str]]:
    """The judge calls `eval judge validate` (absolute mode) makes on its first pass, as recorded arguments."""
    from dokimi.eval.judge_validity import build_validity_pairs, evaluate_pairs, refuse_unpaired_arms

    by_arm: dict[str, dict[str, int]] = {}
    built = build_validity_pairs(answers, {}, n_bases=n_bases, seed=seed, variants=list(variants),
                                 library=library, store=store, by_arm=by_arm)
    if store is not None:
        refuse_unpaired_arms(built.pairs, by_arm, base_flag, variants)
    recorder = _RecordingScorer()
    evaluate_pairs(recorder, built.pairs)
    return recorder.calls


def validity_prompts(answers: Sequence[Any], *, n_bases: int, seed: int, variants: Sequence[str], library: str,
                     store: Any = None, base_flag: str = "--bases") -> list[str]:
    """The prompts of `eval judge validate`'s first pass under the shipped judge prompt."""
    calls = _validity_calls(answers, n_bases=n_bases, seed=seed, variants=variants, library=library,
                            store=store, base_flag=base_flag)
    return [judge_prompt(lib, q, a, ctx) for lib, q, a, ctx in calls]


def wording_prompts(answers: Sequence[Any], *, n_bases: int, seed: int, variants: Sequence[str], library: str,
                    redraws: int, wordings: Iterable[str]) -> tuple[list[str], int]:
    """The prompts of `eval judge wording`: every pair under every condition (the original, each re-draw, each
    rewording), and the number of conditions. A re-draw sends the original prompt again, so it adds the same
    prompts again; the calls a condition makes are the validity calls of that pass."""
    from dokimi.eval.judge_wording import reword

    calls = _validity_calls(answers, n_bases=n_bases, seed=seed, variants=variants, library=library)
    templates: list[Optional[str]] = [None] * (1 + max(0, redraws)) + [reword(JUDGE_PROMPT, name) for name in wordings]
    prompts = [judge_prompt(lib, q, a, ctx, template=t) for t in templates for lib, q, a, ctx in calls]
    return prompts, len(templates)


def checklist_prompts(records: Sequence[Any], points_by_qid: Mapping[Any, list], *, arms: Optional[Sequence[str]] = None,
                      asks: Any = frozenset()) -> list[str]:
    """The prompts `eval score checklist` sends: both polarities of every point of every checked answer."""
    from dokimi.eval.checklist import checklist_jobs, point_prompts

    return [p for _, _, question, answer, points in checklist_jobs(records, dict(points_by_qid), arms=arms, asks=asks)
            for p in point_prompts(question, answer, points)]


def pairwise_prompts(records: Sequence[Any], *, library: str, baseline_arm: str,
                     arms: Optional[Sequence[str]] = None) -> list[str]:
    """The prompts `eval score pairwise` sends for the cheap judge: both orders of every compared pair."""
    from dokimi.eval.pairwise import both_order_prompts, pairwise_jobs

    return [p for _, _, question, answer, base in pairwise_jobs(records, baseline_arm=baseline_arm, arms=arms)
            for p in both_order_prompts(library, question, answer, base)]


def _add_estimates(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Two `price_calls` estimates summed; the cost is None when either has no list price."""
    usd = a["usd"] + b["usd"] if a["usd"] is not None and b["usd"] is not None else None
    return {"calls": a["calls"] + b["calls"], "prompt_tokens": a["prompt_tokens"] + b["prompt_tokens"],
            "reply_tokens": a["reply_tokens"] + b["reply_tokens"], "usd": usd}


def price_plans(plans: Sequence[tuple], *, label: str, dry_run: bool, max_usd: Optional[float]) -> Optional[int]:
    """Print the plan's estimate. None when the run goes on. Otherwise the exit code of the stop, for the caller to
    exit with (only the frontend ends the process): 0 for a dry run, EXIT_INCONCLUSIVE for a run over ``max_usd``
    (or with no list price, or on a CLI login), refused before its first call.

    ``plans`` is one ``(model, provider, prompts, sampling_probe[, reply_tokens])`` per judge or model that makes
    calls; a ``sampling_probe`` adds the one short call a set ``--judge-temperature`` makes first, and
    ``reply_tokens`` (default ``JUDGE_REPLY_TOKENS``) is the reply each call of the plan is priced at. The cap is checked once,
    on this estimate: the judge has no mid-run stop, so a run can cost more than estimated. A plain run is not priced.
    """
    if not dry_run and max_usd is None:
        return None
    est: dict[str, Any] = {"calls": 0, "prompt_tokens": 0, "reply_tokens": 0, "usd": 0.0}
    providers: list[str] = []
    for model, provider, prompts, sampling_probe, *rest in plans:
        part = price_calls(prompts, model, provider, rest[0] if rest else JUDGE_REPLY_TOKENS)
        if sampling_probe:
            from dokimi.eval.arms_run import SAMPLING_PROBE_PROMPT, SAMPLING_PROBE_REPLY_TOKENS

            part = _add_estimates(part, price_calls([SAMPLING_PROBE_PROMPT], model, provider,
                                                    SAMPLING_PROBE_REPLY_TOKENS))
        est = _add_estimates(est, part)
        if part["calls"]:
            providers.append(provider)
    refusal = None
    if est["calls"]:  # a plan with no call is never refused: no model is called
        refusal = next((r for p in providers if (r := cap_refusal(max_usd, est, provider=p))), None)
    print(f"Plan: {label}")
    print(estimate_line(est))
    if dry_run:
        if max_usd is not None:
            print(f"Real run: refused before the first call (exit {EXIT_INCONCLUSIVE}): {refusal}" if refusal else
                  f"Real run: within --max-usd {max_usd:g}; checked once, before the first call")
        print("The estimate is not the bill. Dry run: no model was called and nothing was written.")
        return 0
    if refusal:
        print(f"Error: {refusal}; no call was made", file=sys.stderr)
        return EXIT_INCONCLUSIVE
    return None


def agreement_prompts(records: Sequence[Any], *, library: str, groundings: Sequence[Optional[Mapping[Any, str]]],
                      store: Any = None) -> list[str]:
    """The prompts one `--judge` of `eval judge agreement` sends for one pass per grounding: each answer-mode answer
    of the arms file, with the context `score_measure` resolves for it and its ground truth, if the grounding has one.
    The same text `Judge.score_answer` builds, so the plan needs no judge."""
    from dokimi.eval.cross_judge import scored_answers
    from dokimi.eval.judge_context import JudgeContextStore

    store = store if store is not None else JudgeContextStore()
    jobs = []
    for r, arm, a, question in scored_answers(records):
        context, _ = store.resolve_with_source(r.question_id, arm, dict(a.raw))
        jobs.append((r.question_id, question, a.text or "", context))
    return [judge_prompt(library, question, answer, context, (truth or {}).get(qid))
            for truth in groundings for qid, question, answer, context in jobs]


def add_plan_flags(parser: Any) -> None:
    """``--dry-run`` and ``--max-usd`` on a paid judge or question leaf: the spellings of the `dry_run` and `spend`
    concepts."""
    from dokimi import cli_flags
    from dokimi.cli_types import positive_usd

    cli_flags.add(parser, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="Price the model calls at list prices and print the estimate; call no model, build no "
                       "client, write nothing")
    cli_flags.add(parser, "spend", "--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                  help="Refuse before the first call if the cost estimate exceeds the cap or has no list price "
                       "(USD, exit 3). The cap is checked once, on the estimate; there is no mid-run stop")
