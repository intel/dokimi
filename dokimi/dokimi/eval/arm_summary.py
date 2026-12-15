# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Per-arm rollups over answer records: agentic tool use, cost, and latency.

Split out of :mod:`dokimi.eval.arm_runner` to keep that module under
the repo's 500-line ceiling. All are pure aggregations over the
records ``ArmRunner.run`` produced, read through :mod:`dokimi.records`.
Two are re-attached to ``ArmRunner`` as
``_summarize_agentic_usage`` / ``_cost_summary`` so existing call sites and
tests keep working.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import replace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from dokimi.measure import as_float
from dokimi.metrics.usage import to_record
from dokimi.eval.ask_outcome import ASK_JUDGE_PROMPT_SHA256
from dokimi.eval.stats import mean_in_range
from dokimi.records import ASK, Answer, RecordLike
from dokimi.records import record as as_record
from dokimi.records import records as as_records
from dokimi.spend import Spend

logger = logging.getLogger(__name__)

#: Stamp on an agentic answer's ``tool_usage["counts"]``: its tool counts skip
#: calls that failed (``error`` in the transcript). Unstamped answers counted
#: every attempt, so their tool-use rates do not pair with stamped ones.
TOOL_COUNTS = "completed_calls.v1"
#: A summary whose arm mixes stamped and unstamped answers; pools with nothing.
TOOL_COUNTS_MIXED = TOOL_COUNTS + "+unstamped"


def _tool_counts_stamp(stamped: int, n: int) -> str | None:
    """:data:`TOOL_COUNTS` when every answer with ``tool_usage`` is stamped, None
    when none is. Answers without ``tool_usage`` (an arm that failed to prepare)
    made no calls under either protocol and do not count.
    """
    if stamped == 0:
        return None
    return TOOL_COUNTS if stamped == n else TOOL_COUNTS_MIXED


def refusal_kept(holder: Dict[str, Any], key: str, compute: Callable[[], Any]) -> Any:
    """``compute()``, or None with the refusal in ``holder[key]`` (the first one stays) when it raises OverflowError.

    A score range the statistics refuse (#599, #638) must not drop the run's answers (#750).
    """
    try:
        return compute()
    except OverflowError as exc:
        logger.warning("%s, the run is kept without it: %s", key, exc)
        holder.setdefault(key, str(exc))
        return None


def question_deltas(scores: Mapping[str, Any], baseline_arm: str) -> Tuple[Dict[str, float], Dict[str, str]]:
    """Each scored arm's rounded aggregate minus the baseline's, and the arms whose difference leaves the float range.

    Infinity is not JSON: such a delta is refused by name, not stored (#750).
    """
    deltas: Dict[str, float] = {}
    errors: Dict[str, str] = {}
    base = scores.get(baseline_arm)
    base_agg = base.get("aggregate") if isinstance(base, dict) else None
    if base_agg is None:
        return deltas, errors
    for arm_name, s in scores.items():
        if arm_name == baseline_arm or not isinstance(s, dict) or s.get("aggregate") is None:
            continue
        delta = round(s["aggregate"] - base_agg, 1)
        if math.isfinite(delta):
            deltas[arm_name] = delta
        else:
            errors[arm_name] = "the difference of the scores leaves the float range"
    return deltas, errors


def _count_skill(s: Dict[str, Any], skill: Mapping[str, Any]) -> None:
    """Add one answer's skill fields to an arm's running counts.

    ``loaded`` is the printed-text rule: a read whose text the model never saw
    is a call (``called``), not a load (code arms).
    """
    if skill.get("offered"):
        s["skill_offered_n"] += 1
    if skill.get("called"):
        s["skill_called_n"] += 1
    if skill.get("loaded"):
        s["skill_loaded_n"] += 1
    s["skill_call_total"] += int(skill.get("call_count") or 0)


def summarize_agentic_usage(records: Iterable[RecordLike]) -> Dict[str, Any]:
    """Aggregate tool-use/discoverability signals from answer records.

    Each arm carries ``tool_counts`` (see :func:`_tool_counts_stamp`) unless no
    answer of the arm was stamped, the protocol of runs before the stamp existed.
    """
    stats: Dict[str, Dict[str, Any]] = {}
    for rec in as_records(records, source="answers", kind="answers"):
        for arm_name, answer in rec.answers.items():
            arm = answer.raw
            if not arm.get("agentic"):
                continue
            s = stats.setdefault(
                arm_name,
                {
                    "n": 0,
                    "tool_call_total": 0,
                    "tool_used_n": 0,
                    "iteration_total": 0,
                    "skill_offered_n": 0,
                    "skill_called_n": 0,
                    "skill_loaded_n": 0,
                    "skill_call_total": 0,
                    "usage_n": 0,
                    "stamped_n": 0,
                },
            )
            s["n"] += 1
            tool_calls = int(arm.get("tool_call_count") or 0)
            s["tool_call_total"] += tool_calls
            if tool_calls > 0:
                s["tool_used_n"] += 1
            s["iteration_total"] += int(arm.get("iterations") or 0)

            usage = arm.get("tool_usage") or {}
            if usage:
                s["usage_n"] += 1
                s["stamped_n"] += int(usage.get("counts") == TOOL_COUNTS)
            _count_skill(s, usage.get("skill") or {})

    summary: Dict[str, Any] = {}
    for arm_name, s in stats.items():
        n = s["n"] or 1
        skill_offered_n = s["skill_offered_n"] or 0
        summary[arm_name] = {
            "n": s["n"],
            "avg_tool_calls": round(s["tool_call_total"] / n, 2),
            "tool_use_rate": round(s["tool_used_n"] / n, 3),
            "avg_iterations": round(s["iteration_total"] / n, 2),
            "skill_offered_n": skill_offered_n,
            "skill_called_n": s["skill_called_n"],
            "skill_loaded_n": s["skill_loaded_n"],
            "skill_load_rate": (
                round(s["skill_loaded_n"] / skill_offered_n, 3)
                if skill_offered_n else None
            ),
            "avg_skill_calls": (
                round(s["skill_call_total"] / skill_offered_n, 2)
                if skill_offered_n else None
            ),
        }
        stamp = _tool_counts_stamp(s["stamped_n"], s["usage_n"])
        if stamp is not None:
            summary[arm_name]["tool_counts"] = stamp
    return summary

SKILL_ARM_KINDS = ("skill_agent", "skill_catalog")


def _offers_skill(arm: Mapping[str, Any]) -> bool:
    """Whether an arm offered a skill tool, read from its tools or its arm kind.

    The kind covers a failure with no tool record (``prepare_failed``), and the
    sub-treatment kinds cover a combined arm.
    """
    if ((arm.get("tool_usage") or {}).get("skill") or {}).get("offered"):
        return True
    meta = arm.get("metadata") or {}
    kinds = [meta.get("arm_kind")] + [t.get("arm_kind") for t in meta.get("treatments") or []
                                      if isinstance(t, dict)]
    return any(k in SKILL_ARM_KINDS for k in kinds)


def summarize_skill_selection(records: Iterable[RecordLike]) -> Dict[str, Any]:
    """Score the skills each agentic arm loaded first against ``expected_skill``.

    Only records that carry an ``expected_skill`` key count. Its value is a skill
    name, a list of acceptable names (sibling skills that serve the same problem),
    or ``None`` — no skill should load. Arms that offered no skill are skipped.

    The skills loaded in the first turn that loaded any are one choice. ``recall``
    and ``precision`` (hits over questions where any skill loaded) are strict: a hit needs every one of them acceptable. ``recall_any`` (one
    acceptable skill among them), ``multi_load_rate`` and ``mean_first_turn_loads``
    show how far the strict figure depends on multi-loading.
    """
    stats: Dict[str, Dict[str, Any]] = {}
    for rec in as_records(records, source="answers", kind="answers"):
        if rec.expected_skills is None:
            continue
        ok = set(rec.expected_skills)
        for arm_name, answer in rec.answers.items():
            arm = answer.raw
            skill = (arm.get("tool_usage") or {}).get("skill") or {}
            # A failed run still belongs to a skill arm; dropping it silently
            # would score a 9-of-10 failure as 1/1 correct.
            if not _offers_skill(arm):
                continue
            failed = bool(arm.get("error"))
            s = stats.setdefault(arm_name, {
                "n": 0, "correct": 0, "pos": 0, "hit": 0, "misroute": 0,
                "neg": 0, "false_trigger": 0, "failed": 0, "confusion": {},
                "hit_any": 0, "loaded_n": 0, "multi": 0, "turn_loads": 0,
            })
            if failed:
                s["failed"] += 1
                # An empty final reply fails the answer, not the choice: the skills were
                # loaded before it came back empty, so the choice is still scored.
                if arm.get("error") != "empty_reply":
                    continue
            first = skill.get("selected")
            # Skills loaded together in the first turn are one choice. It is a hit
            # only if every one of them is acceptable: crediting "the right one is
            # among them" scores loading the whole catalog as a perfect hit.
            turn = list(skill.get("first_turn_loaded") or ([first] if first else []))
            hit = bool(turn) and all(x in ok for x in turn)
            hit_any = any(x in ok for x in turn)
            s["n"] += 1
            if turn:
                s["loaded_n"] += 1
                s["multi"] += len(turn) > 1
                s["turn_loads"] += len(turn)
            if ok:
                s["pos"] += 1
                s["hit"] += hit
                s["hit_any"] += hit_any
                s["misroute"] += bool(turn) and not hit
            else:
                s["neg"] += 1
                s["false_trigger"] += bool(turn)
            s["correct"] += hit if ok else not turn
            key = "|".join(sorted(ok)) or "(none)"
            row = s["confusion"].setdefault(key, {})
            picked = ("+".join(turn) if len(turn) <= 3 else f"({len(turn)} skills)") if turn else "(none)"
            row[picked] = row.get(picked, 0) + 1

    def rate(a: int, b: int) -> Any:
        return round(a / b, 3) if b else None

    return {
        arm_name: {
            "n": s["n"],
            "n_positive": s["pos"],
            "n_negative": s["neg"],
            "n_failed": s["failed"],
            "selection_accuracy": rate(s["correct"], s["n"]),
            "recall": rate(s["hit"], s["pos"]),
            # Of the questions where the arm loaded a skill, the share where every
            # loaded skill was acceptable (misroutes and false triggers count against).
            "precision": rate(s["hit"], s["loaded_n"]),
            # Lenient: the right skill was among those loaded in the first turn.
            "recall_any": rate(s["hit_any"], s["pos"]),
            "multi_load_rate": rate(s["multi"], s["loaded_n"]),
            "mean_first_turn_loads": rate(s["turn_loads"], s["loaded_n"]),
            "misroute_rate": rate(s["misroute"], s["pos"]),
            "false_trigger_rate": rate(s["false_trigger"], s["neg"]),
            "confusion": s["confusion"],
        }
        for arm_name, s in stats.items()
    }


def cost_summary(records: Iterable[RecordLike]) -> Dict[str, Any]:
    """Per-arm rollup of cost, tokens, latency, TTFT, and cache-hit ratio.

    Sums the per-row ``metrics{}`` blocks into a :class:`dokimi.spend.Spend`.
    ``total_cost_usd`` is the priced calls' sum, with ``cost_known_n`` of
    ``total_llm_calls`` priced; the cache-hit ratio guards against a zero
    prompt-token denominator. Token totals and cache-hit ratios include recorded
    usage from replayed answers for comparisons. ``paid_tokens`` gives the token
    totals for the current run's paid calls when any answers were replayed.
    """
    per_arm: Dict[str, Dict[str, Any]] = {}
    for rec in as_records(records, source="answers", kind="answers"):
        for arm_name, answer in rec.answers.items():
            m = answer.raw.get("metrics")
            if not isinstance(m, dict):
                continue
            acc = per_arm.setdefault(arm_name, {
                "n": 0, "spend": Spend(), "replayed_usage": Spend(), "saw_replay": False,
                "latency_sec": 0.0, "ttft_sec_sum": 0.0, "ttft_n": 0,
            })
            acc["n"] += 1
            usage = to_record(m)
            acc["spend"].add(replace(usage, replayed=answer.replayed))
            if answer.replayed:
                acc["replayed_usage"].add(usage)
                acc["saw_replay"] = True
            acc["latency_sec"] += m.get("latency_sec", 0.0) or 0.0
            if m.get("ttft_sec") is not None:
                acc["ttft_sec_sum"] += m["ttft_sec"]
                acc["ttft_n"] += 1

    out: Dict[str, Any] = {}
    for arm_name, acc in per_arm.items():
        n = acc["n"] or 1
        spend = acc["spend"]
        recorded = spend + acc["replayed_usage"]
        row = {
            "n": acc["n"],
            **spend_fields(spend),
            **{field: getattr(recorded, field) for field in SPEND_FIELDS[3:]},
            "replayed_calls": spend.replayed_calls,
            "mean_latency_sec": round(acc["latency_sec"] / n, 4),
            "mean_ttft_sec": (round(acc["ttft_sec_sum"] / acc["ttft_n"], 4)
                              if acc["ttft_n"] else None),
            "cache_hit_ratio": (round(recorded.cache_read_tokens / recorded.prompt_tokens, 4)
                                if recorded.prompt_tokens else None),
        }
        if acc["saw_replay"]:
            row["paid_tokens"] = {field: getattr(spend, field) for field in SPEND_FIELDS[3:]}
        out[arm_name] = row
    return out


#: The fields of an arm's ``cost_summary`` row that its :class:`Spend` writes.
SPEND_FIELDS = ("total_cost_usd", "cost_known_n", "total_llm_calls", "prompt_tokens", "completion_tokens",
                "total_tokens")


def spend_fields(spend: Spend) -> Dict[str, Any]:
    """The :data:`SPEND_FIELDS` of an arm's row.

    ``total_cost_usd`` is the priced calls' sum and ``cost_known_n`` the calls it covers: when
    fewer than ``total_llm_calls``, the dollar figure is a partial sum (some calls had no price).
    """
    return {"total_cost_usd": spend.known_usd, "cost_known_n": spend.priced_calls, "total_llm_calls": spend.calls,
            "prompt_tokens": spend.prompt_tokens, "completion_tokens": spend.completion_tokens,
            "total_tokens": spend.total_tokens}


def row_cost(row: Mapping[str, Any]) -> Optional[Spend]:
    """The calls and dollars of an arm's ``cost_summary`` row as a :class:`Spend`; ``None`` when it lacks a count.

    A row with no dollar total has every call unpriced, as :attr:`Spend.known_usd` writes none then.
    The token counts are not read: they pool apart (:func:`pooled_spend_fields`).
    """
    counts = [c for c in map(row.get, SPEND_FIELDS[1:3]) if isinstance(c, int) and not isinstance(c, bool)]
    if len(counts) < 2:
        return None
    priced, calls = counts
    usd = as_float(row.get("total_cost_usd"))
    return Spend(calls=calls, unpriced_calls=calls - priced if usd is not None else calls, spent_usd=usd or 0.0)


def pooled_spend_fields(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The :data:`SPEND_FIELDS` of rows pooled, each total ``None`` where a row lacks what it needs.

    The dollars and calls are the rows' :class:`Spend` sum when each has both call counts, so an
    unpriced row counts as unpriced calls; each token count is summed apart, so a row lacking one
    leaves only that total unknown.
    """
    def summed(f: str) -> Any:
        return sum(r[f] for r in rows) if all(r.get(f) is not None for r in rows) else None

    costs = [cost for cost in map(row_cost, rows) if cost is not None]
    if len(costs) == len(rows):
        cost_part = {f: v for f, v in spend_fields(sum(costs, Spend())).items() if f in SPEND_FIELDS[:3]}
    else:
        cost_part = {f: summed(f) for f in SPEND_FIELDS[:3]}
    return {**cost_part, **{f: summed(f) for f in SPEND_FIELDS[3:]}}


def unjudged_cell(answer: Optional[Answer]) -> Optional[Dict[str, str]]:
    """The cell of an answer that is not judged: an error for an errored or empty one, ``None`` for none."""
    if answer is None:
        return None
    return {"error": answer.error or "empty_reply"}


def empty_reply_cell(rec: Any, metadata: Any, started: float, **extra: Any) -> Dict[str, Any]:
    """The answer cell of a call that returned no text: an error, never an answer.

    The call was paid for, so its usage (*rec*) is still recorded. *started* is the ``time.time()``
    at the start of the arm; *extra* carries what the agent loop adds to a cell.
    """
    return {"error": "empty_reply", "answer": None, "token_usage": rec.as_token_usage_dict(),
            "metrics": rec.as_metrics_dict(), "metadata": metadata,
            "elapsed_sec": round(time.time() - started, 2), **extra}


def cell_values(evaluations: Iterable[Any], arm_names: Sequence[str]) -> Tuple[Dict[str, List[float]], Dict[str, int]]:
    """Per arm, the aggregates that count, and how many cells errored instead.

    An errored cell (the answer call failed, or the judge raised) has no aggregate, so it
    is left out of the mean and its ``n``; the errors are counted apart, not as scores.
    """
    values: Dict[str, List[float]] = {name: [] for name in arm_names}
    errors: Dict[str, int] = {name: 0 for name in arm_names}
    for ev in as_records(evaluations, source="evaluations", kind="evaluations"):
        for arm_name, cell in ev.scores.items():
            if (v := ev.score(arm_name)) is not None:
                values.setdefault(arm_name, []).append(float(v))
            elif cell is not None and cell.error:
                errors[arm_name] = errors.get(arm_name, 0) + 1
    return values, errors


def per_arm_block(values: Mapping[str, List[float]], errors: Mapping[str, int]) -> Dict[str, Dict[str, Any]]:
    """The per-arm mean, count and error count for the aggregates :func:`cell_values` returned."""
    return {name: {"avg_aggregate": round(mean_in_range(vals), 1) if vals else None, "n": len(vals),
                   "errors": errors.get(name, 0)} for name, vals in values.items()}


def paired_mean_fields(stats: Mapping[str, Any], arm_values: Sequence[float]) -> Dict[str, Any]:
    """An arm's mean and count over the questions it and the baseline both scored, beside its ``delta_vs_baseline``.

    Nothing when the arm has no delta (the baseline, no complete pair, a refused range), so the
    fields never stand without a delta they agree with. ``avg_aggregate`` and ``n`` stay over every scored question.
    """
    if stats.get("delta_vs_baseline") is None or not arm_values:
        return {}
    return {"paired_avg_aggregate": round(mean_in_range(arm_values), 1), "paired_n": len(arm_values)}


def split_outcomes(evaluations: Iterable[Any]) -> Tuple[List[Any], List[Any]]:
    """The answer rows and the ask rows of an evaluations list (``expected_outcome``).

    An ask row is graded by the ask rubric, a different question from the answer rubric, so the
    headline never pools the two. Rows keep their order and their own dict.
    """
    answers: List[Any] = []
    asks: List[Any] = []
    for ev in evaluations:
        (asks if as_record(ev, source="evaluations", kind="evaluations").expected_outcome == ASK
         else answers).append(ev)
    return answers, asks


def ask_summary(asks: Sequence[Any], arm_names: Sequence[str]) -> Dict[str, Any]:
    """The ask rows reported apart from the headline: how many, and each arm's mean over them."""
    values, errors = cell_values(asks, arm_names)
    return {"cells": len(asks), "per_arm": per_arm_block(values, errors)}


def ask_stamp(summary: Mapping[str, Any]) -> Dict[str, Any]:
    """The ask rubric's hash, stamped on the run when its summary carries an ask block."""
    return {"ask_judge_prompt_sha256": ASK_JUDGE_PROMPT_SHA256} if "ask" in summary else {}
