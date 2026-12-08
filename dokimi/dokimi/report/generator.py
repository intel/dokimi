# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Generate reports from evaluation results."""

import json
import logging
from typing import List, Dict, Any, Optional, Sequence
from collections import defaultdict

from dokimi.gate.trust_gate import evaluate_trust, format_trust_block, trust_label
from dokimi.eval.diagnoser import (
    summarise_diagnoses,
    DIAGNOSIS_LABELS,
    DIAGNOSIS_DESCRIPTIONS,
)
from dokimi.eval.stats import paired_summary
from dokimi.records import ASK, BASELINE, CONTEXT, Record, records
from dokimi.report import fmt

#: The persisted condition key each report column reads.
_MODES = {"with_docs": CONTEXT, "without_docs": BASELINE}

logger = logging.getLogger(__name__)


class ReportGenerator:
    """
    Generate analysis reports from eval results.
    
    Features:
    - Topic clustering (by persona + keywords)
    - Top/bottom performers
    - WITH vs WITHOUT comparison by cluster
    - Identify doc gaps
    """
    
    def __init__(self):
        pass
    
    def generate_report(
        self,
        eval_data: Dict[str, Any],
        questions_data: Dict[str, Any],
        output_format: str = "markdown",
        multirun_with_averages: Optional[List[float]] = None,
        trust_thresholds: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Generate comprehensive report.

        Args:
            eval_data: Loaded eval JSON (from Judge)
            questions_data: Loaded questions JSON (for clustering)
            output_format: "markdown" or "json"
            multirun_with_averages: Per-run context-arm means from N-run mode
            trust_thresholds: Override default trust gate thresholds
        """
        # Ask questions are graded by their own rubric: every statistic below is over the answer rows.
        evaluations = [e for e in records(eval_data.get("evaluations", []), source="evaluations", kind="evaluations")
                       if e.expected_outcome != ASK]
        questions = questions_data.get("questions", [])
        
        # Build question lookup
        q_lookup = {q["id"]: q for q in questions}
        
        # Overall stats
        stats = self._compute_stats(evaluations)
        
        # Top/bottom performers
        top_with = self._top_performers(evaluations, "with_docs", limit=10)
        bottom_with = self._bottom_performers(evaluations, "with_docs", limit=10)
        
        # Delta analysis
        top_deltas = self._top_deltas(evaluations, limit=10)
        bottom_deltas = self._bottom_deltas(evaluations, limit=10)
        
        # Cluster by topic
        clusters = self._cluster_by_topic(evaluations, q_lookup)

        # Failure analysis
        failure_summary = summarise_diagnoses(evaluations)

        # Trust verdict ("Can we trust this run?")
        trust_verdict = evaluate_trust(
            evaluations,
            thresholds=trust_thresholds,
            multirun_with_averages=multirun_with_averages,
        )

        # Source breakdown
        sources_summary = self._compute_source_summary(evaluations, q_lookup)

        # Evaluator-independence warning (non-fatal)
        temp_meta = eval_data.get("run_metadata") if isinstance(eval_data, dict) else None
        run_meta = temp_meta if isinstance(temp_meta, dict) else {}
        answer_model = run_meta.get("answer_model")
        answer_provider = run_meta.get("answer_provider")
        judge_model = run_meta.get("judge_model")
        judge_provider = run_meta.get("judge_provider")
        question_set_hash = run_meta.get("question_set_hash")
        evaluator_independence_warning = bool(
            run_meta.get("evaluator_independence_warning")
            or (
                answer_model and answer_provider and judge_model and judge_provider
                and str(answer_model).strip().lower() == str(judge_model).strip().lower()
                and str(answer_provider).strip().lower() == str(judge_provider).strip().lower()
            )
        )

        if output_format == "json":
            return json.dumps({
                "stats": stats,
                "top_with_docs": top_with,
                "bottom_with_docs": bottom_with,
                "top_deltas": top_deltas,
                "bottom_deltas": bottom_deltas,
                "clusters": clusters,
                "sources_summary": sources_summary,
                "failure_analysis": failure_summary,
                "trust": {
                    "verdict": trust_label(trust_verdict),
                    "trusted": trust_verdict.is_trusted,
                    # Read with "verdict": a PASS with entries here passed without
                    # running those checks (the novelty gate's as_dict carries the same).
                    "not_measured": trust_verdict.not_measured,
                    "checks": [
                        {"name": c.name, "passed": c.passed, "value": c.value,
                         "threshold": c.threshold, "message": c.message, "severity": c.severity,
                         "measured": c.measured}
                        for c in trust_verdict.checks
                    ],
                },
                "warnings": {
                    "evaluator_independence": evaluator_independence_warning,
                    "answer_model": answer_model,
                    "answer_provider": answer_provider,
                    "judge_model": judge_model,
                    "judge_provider": judge_provider,
                    "question_set_hash": question_set_hash,
                },
            }, indent=2)
        else:
            return self._format_markdown(
                stats, top_with, bottom_with, top_deltas, bottom_deltas,
                clusters, failure_summary,
                sources_summary=sources_summary,
                evaluator_independence_warning=evaluator_independence_warning,
                answer_model=answer_model,
                answer_provider=answer_provider,
                judge_model=judge_model,
                judge_provider=judge_provider,
                question_set_hash=question_set_hash,
                trust_verdict=trust_verdict,
            )
    
    def _compute_stats(self, evaluations: Sequence[Record]) -> Dict[str, Any]:
        """Compute overall statistics over the complete pairs (see ``paired_summary``)."""
        s = paired_summary(evaluations)
        return {
            "total_questions": s.total,
            "paired_questions": s.paired,
            "unpaired_questions": s.unpaired,
            "delta_overflow_questions": s.delta_overflow,
            "with_docs": _stat_block(s, s.with_mean, s.with_min, s.with_max),
            "without_docs": _stat_block(s, s.without_mean, s.without_min, s.without_max),
            "delta": _stat_block(s, s.delta_mean, s.delta_min, s.delta_max),
            "doc_improvements": s.improvements,
            "doc_degradations": s.degradations,
        }
    
    def _top_performers(self, evaluations: Sequence[Record], mode: str, limit: int) -> List[Dict]:
        """Get top N by aggregate score, over the complete pairs (the population the Overall Max covers)."""
        scored = [(s, e) for e in _complete_pairs(evaluations) if (s := e.score(_MODES[mode])) is not None]
        scored.sort(reverse=True, key=lambda x: x[0])
        return [
            {
                "question_id": e.question_id,
                "score": s,
                "question_text": e.question_text[:80]
            }
            for s, e in scored[:limit]
        ]
    
    def _bottom_performers(self, evaluations: Sequence[Record], mode: str, limit: int) -> List[Dict]:
        """Get bottom N by aggregate score, over the complete pairs (the population the Overall Max covers)."""
        scored = [(s, e) for e in _complete_pairs(evaluations) if (s := e.score(_MODES[mode])) is not None]
        scored.sort(key=lambda x: x[0])
        return [
            {
                "question_id": e.question_id,
                "score": s,
                "question_text": e.question_text[:80]
            }
            for s, e in scored[:limit]
        ]
    
    def _top_deltas(self, evaluations: Sequence[Record], limit: int) -> List[Dict]:
        """Get top N improvements (WITH - WITHOUT), positive deltas only."""
        # Both arms scored: a delta next to an unscored arm has no row to show.
        deltas = [(d, e) for e in evaluations if (d := e.delta) is not None and d > 0
                  and e.score(CONTEXT) is not None and e.score(BASELINE) is not None]
        deltas.sort(reverse=True, key=lambda x: x[0])
        return [
            {
                "question_id": e.question_id,
                "delta": d,
                "with_score": e.score(CONTEXT),
                "without_score": e.score(BASELINE),
                "question_text": e.question_text[:80]
            }
            for d, e in deltas[:limit]
        ]
    
    def _bottom_deltas(self, evaluations: Sequence[Record], limit: int) -> List[Dict]:
        """Get bottom N (worst degradations from docs), negative deltas only."""
        # Both arms scored: a delta next to an unscored arm has no row to show.
        deltas = [(d, e) for e in evaluations if (d := e.delta) is not None and d < 0
                  and e.score(CONTEXT) is not None and e.score(BASELINE) is not None]
        deltas.sort(key=lambda x: x[0])
        return [
            {
                "question_id": e.question_id,
                "delta": d,
                "with_score": e.score(CONTEXT),
                "without_score": e.score(BASELINE),
                "question_text": e.question_text[:80]
            }
            for d, e in deltas[:limit]
        ]
    
    def _cluster_by_topic(
        self,
        evaluations: Sequence[Record],
        q_lookup: Dict[Any, Dict]
    ) -> List[Dict[str, Any]]:
        """
        Cluster questions by the first ``topics`` and ``personas`` entries of the
        question file, labelled ``topic / persona``; a question with neither falls
        back to ``persona_id``, then ``unknown``.
        
        Returns list of clusters with stats.
        """
        # Extract topics from questions
        topic_map = defaultdict(list)
        
        for e in evaluations:
            q = q_lookup.get(e.question_id, {})
            
            topic_map[_cluster_key(q)].append(e)
        
        # Compute stats per cluster
        clusters = []
        for topic, evals in topic_map.items():
            clusters.append({"topic": " / ".join(t for t in topic if t), **_arm_means(evals)})
        
        # Sort by delta (worst first)
        clusters.sort(key=lambda x: (x["delta_avg"] is None, x["delta_avg"] or 0.0))
        
        return clusters
    
    def _compute_source_summary(self, evaluations: Sequence[Record], q_lookup: Dict[Any, Dict]) -> List[Dict[str, Any]]:
        """Compute performance broken down by question source_type (generated vs manual)."""
        source_map = defaultdict(list)
        for e in evaluations:
            q = q_lookup.get(e.question_id, {})
            # Default to unknown if not present
            stype = q.get("source_type", "unknown")
            source_map[stype].append(e)

        results = []
        for stype, evals in source_map.items():
            results.append({"source_type": stype, **_arm_means(evals)})
            
        results.sort(key=lambda x: x["source_type"])
        return results

    def _format_markdown(
        self,
        stats: Dict,
        top_with: List[Dict],
        bottom_with: List[Dict],
        top_deltas: List[Dict],
        bottom_deltas: List[Dict],
        clusters: List[Dict],
        failure_summary: Optional[Dict] = None,
        sources_summary: Optional[List[Dict]] = None,
        evaluator_independence_warning: bool = False,
        answer_model: Optional[str] = None,
        answer_provider: Optional[str] = None,
        judge_model: Optional[str] = None,
        judge_provider: Optional[str] = None,
        question_set_hash: Optional[str] = None,
        trust_verdict=None,
    ) -> str:
        """Format report as Markdown."""
        lines = _md_header(stats, question_set_hash, trust_verdict)
        lines += _md_overall(stats)
        if evaluator_independence_warning:
            lines += _md_integrity_warning(answer_model, answer_provider, judge_model, judge_provider)
        lines += _md_top_scores(top_with)
        lines += _md_bottom_scores(bottom_with)
        lines += _md_top_deltas(top_deltas)
        lines += _md_bottom_deltas(bottom_deltas)
        lines += _md_topics(clusters)
        if sources_summary:
            lines += _md_sources(sources_summary)
        if failure_summary:
            lines += _md_failures(failure_summary)
        lines += _md_recommendations(stats, clusters)
        return "\n".join(lines)


def _md_header(stats: Dict, question_set_hash: Optional[str], trust_verdict) -> List[str]:
    """Title, question count and set id, then the trust block when there is a verdict."""
    lines = [
        "# Documentation Quality Report",
        "",
        f"**Total Questions:** {stats['total_questions']}",
        f"**Question Set ID:** `{question_set_hash}`" if question_set_hash else "**Question Set ID:** _(not recorded)_",
        "",
    ]
    # Trust block — placed right after header, before stats
    if trust_verdict is not None:
        lines.append(format_trust_block(trust_verdict))
    return lines


def _md_overall(stats: Dict) -> List[str]:
    """The overall arm means and delta, the unpaired note, and the improvement and degradation counts."""
    lines = [
        "## Overall Statistics",
        "",
        "| Metric | Context Arm | Baseline | Delta |",
        "|--------|-----------|--------------|-------|",
        f"| Average | {fmt.fixed(stats['with_docs']['avg'])} | {fmt.fixed(stats['without_docs']['avg'])} "
        f"| **{fmt.signed(stats['delta']['avg'])}** |",
        f"| Min | {fmt.fixed(stats['with_docs']['min'])} | {fmt.fixed(stats['without_docs']['min'])} "
        f"| {fmt.signed(stats['delta']['min'])} |",
        f"| Max | {fmt.fixed(stats['with_docs']['max'])} | {fmt.fixed(stats['without_docs']['max'])} "
        f"| {fmt.signed(stats['delta']['max'])} |",
        "",
    ]
    lines += _unpaired_note(stats)
    lines += [
        f"- **Improvements:** {stats['doc_improvements']} questions (context helped)",
        f"- **Degradations:** {stats['doc_degradations']} questions (context hurt)",
        "",
    ]
    return lines


def _md_integrity_warning(
    answer_model: Optional[str],
    answer_provider: Optional[str],
    judge_model: Optional[str],
    judge_provider: Optional[str],
) -> List[str]:
    """Warning that the answering and judging model/provider were the same."""
    answer_provider_safe = answer_provider or "unknown"
    answer_model_safe = answer_model or "unknown"
    judge_provider_safe = judge_provider or "unknown"
    judge_model_safe = judge_model or "unknown"
    return [
        "## ⚠️ Evaluation Integrity Warning",
        "",
        "Answering and judging used the same model/provider. This can bias scores (self-referential evaluation risk).",
        "",
        f"- **Answer model:** {answer_provider_safe}/{answer_model_safe}",
        f"- **Judge model:** {judge_provider_safe}/{judge_model_safe}",
        "- **Status:** run completed, but interpret results with caution.",
        "",
    ]


def _md_top_scores(top_with: List[Dict]) -> List[str]:
    """Top 10 questions by context-arm score."""
    lines = [
        "---",
        "",
        "## Top 10: Best Context-Arm Performance",
        "",
        "| Question ID | Score | Question Text |",
        "|-------------|-------|---------------|",
    ]
    lines += _score_rows(top_with)
    return lines


def _md_bottom_scores(bottom_with: List[Dict]) -> List[str]:
    """Bottom 10 questions by context-arm score."""
    lines = [
        "",
        "---",
        "",
        "## Bottom 10: Worst Context-Arm Performance",
        "",
        "| Question ID | Score | Question Text |",
        "|-------------|-------|---------------|",
    ]
    lines += _score_rows(bottom_with)
    return lines


def _md_top_deltas(top_deltas: List[Dict]) -> List[str]:
    """Top 10 questions where the context arm helped most."""
    lines = [
        "",
        "---",
        "",
        "## Top 10: Biggest Improvements (context helped most)",
        "",
        "| Question ID | Delta | Context Arm | Baseline | Question Text |",
        "|-------------|-------|------|---------|---------------|",
    ]
    lines += _delta_rows(top_deltas)
    return lines


def _md_bottom_deltas(bottom_deltas: List[Dict]) -> List[str]:
    """Bottom 10 questions where the context arm hurt most."""
    lines = [
        "",
        "---",
        "",
        "## Bottom 10: Biggest Degradations (context hurt most)",
        "",
        "| Question ID | Delta | Context Arm | Baseline | Question Text |",
        "|-------------|-------|------|---------|---------------|",
    ]
    lines += _delta_rows(bottom_deltas)
    return lines


def _score_rows(items: List[Dict]) -> List[str]:
    """One row per question with its context-arm score."""
    return [
        f"| {fmt.cell(item['question_id'])} | {fmt.fixed(item['score'])} | {fmt.cell(item['question_text'])}... |"
        for item in items
    ]


def _delta_rows(items: List[Dict]) -> List[str]:
    """One row per question: its delta, the two arm scores and the question text."""
    return [
        f"| {fmt.cell(item['question_id'])} | **{fmt.signed(item['delta'])}** | "
        f"{fmt.fixed(item['with_score'])} | {fmt.fixed(item['without_score'])} | "
        f"{fmt.cell(item['question_text'])}... |"
        for item in items
    ]


def _md_topics(clusters: List[Dict]) -> List[str]:
    """Per topic/persona cluster: count and arm means."""
    lines = [
        "",
        "---",
        "",
        "## Performance by Topic/Persona",
        "",
        "| Topic | Count | Context Arm Avg | Baseline Avg | Delta |",
        "|-------|-------|----------|-------------|-------|",
    ]
    lines += _means_rows(clusters, "topic")
    return lines


def _md_sources(sources_summary: List[Dict]) -> List[str]:
    """Arm means per question source type (generated vs manual)."""
    lines = [
        "",
        "---",
        "",
        "## Performance by Question Source",
        "",
        "| Source Type | Count | Context Arm Avg | Baseline Avg | Delta |",
        "|-------------|-------|----------|-------------|-------|",
    ]
    lines += _means_rows(sources_summary, "source_type")
    return lines


def _means_rows(entries: List[Dict], label_key: str) -> List[str]:
    """One row per group with its counts and arm means."""
    return [
        f"| {fmt.cell(entry[label_key])} | {_count_cell(entry)} | "
        f"{fmt.fixed(entry['with_avg'])} | {fmt.fixed(entry['without_avg'])} | "
        f"**{fmt.signed(entry['delta_avg'])}** |"
        for entry in entries
    ]


def _md_failures(failure_summary: Dict) -> List[str]:
    """Diagnosis counts and rates, then the worst questions with a negative delta."""
    lines = [
        "",
        "---",
        "",
        "## Failure Analysis",
        "",
        "Breakdown of *why* documentation helped or failed for each question.",
        "",
        "| Diagnosis | Count | Rate | Description |",
        "|-----------|------:|-----:|-------------|",
    ]
    counts = failure_summary.get("counts", {})
    total_q = failure_summary.get("total", 1)
    for label, display in DIAGNOSIS_LABELS.items():
        count = counts.get(label, 0)
        rate = fmt.percent(count / total_q) if total_q else "n/a"  # the pipeline may judge 0 answers
        desc = DIAGNOSIS_DESCRIPTIONS.get(label, "")
        lines.append(f"| {fmt.cell(display)} | {count} | {rate} | {fmt.cell(desc)} |")

    # Detail table for failures (delta < 0)
    failures = failure_summary.get("failures", [])
    if failures:
        lines.extend([
            "",
            f"### Questions with Negative Delta ({len(failures)} total)",
            "",
            "| Question ID | Delta | Diagnosis | Evidence |",
            "|-------------|------:|-----------|---------|",
        ])
        for e in sorted(failures, key=lambda x: x.get("delta") or 0)[:20]:
            diag = e.get("diagnosis") or {}
            label = diag.get("label", "?")
            display = DIAGNOSIS_LABELS.get(label, label)
            evidence = diag.get("evidence", {})
            ev_str = ", ".join(
                f"{k}={v}" for k, v in evidence.items()
                if k != "delta" and v is not None
            )
            lines.append(
                f"| {fmt.cell(e['question_id'])} | **{fmt.signed(e.get('delta') or 0)}** "
                f"| {fmt.cell(display)} | {fmt.cell(ev_str)} |"
            )
    return lines


def _md_recommendations(stats: Dict, clusters: List[Dict]) -> List[str]:
    """The overall recommendation, then the topics whose context arm is clearly worse."""
    lines = [
        "",
        "---",
        "",
        "## Recommendations",
        "",
    ]
    lines += _overall_advice(stats)
    lines.append("")
    # Identify worst clusters
    worst_clusters = [c for c in clusters if c["delta_avg"] is not None and c["delta_avg"] < -1]
    if worst_clusters:
        lines.append("### Topics Needing Doc Improvements:")
        lines.append("")
        for c in worst_clusters[:5]:
            lines.append(f"- **{c['topic']}** (delta: {fmt.signed(c['delta_avg'])})")
    return lines


def _stat_block(
    s: Any, mean: Optional[float], low: Optional[float], high: Optional[float]
) -> Dict[str, Optional[float]]:
    """avg, min and max of one statistic, rounded; all None when no question is a complete pair or the statistic has no value."""
    if not s.paired or mean is None or low is None or high is None:
        return {"avg": None, "min": None, "max": None}  # no value, not a zero
    return {"avg": round(mean, 1), "min": round(low, 1), "max": round(high, 1)}


def _overall_advice(stats: Dict[str, Any]) -> List[str]:
    """The Overall recommendation lines; no conclusion is drawn without a complete pair."""
    if not stats["paired_questions"]:
        return ["⚪ **Overall:** no complete pairs, so no conclusion can be drawn."]
    if stats["delta"]["avg"] is None:
        return ["⚪ **Overall:** a paired difference leaves the float range, so there is no delta and no conclusion."]
    if stats["delta"]["avg"] < 0:
        return ["⚠️ **Overall:** Documentation is hurting answer quality. Consider:",
                "- Improving retrieval relevance",
                "- Adding more specific examples to docs",
                "- Removing outdated/misleading content"]
    if stats["delta"]["avg"] > 2:
        return ["✅ **Overall:** Documentation is significantly helping. Continue:",
                "- Maintaining doc quality",
                "- Expanding coverage for low-performing topics"]
    return ["⚪ **Overall:** Documentation has minimal impact. Consider:",
            "- Improving doc discoverability",
            "- Adding more practical examples"]


def _first(value: Any) -> str:
    """The first entry of a list-valued question field, or "" when there is none."""
    if isinstance(value, (list, tuple)) and value:
        return str(value[0])
    return ""


def _cluster_key(question: Dict[str, Any]) -> tuple[str, ...]:
    """``(topic, persona)`` from the question's lists, kept apart even when one is empty;
    ``(persona_id,)``, then ``("unknown",)`` when it has neither."""
    key = (_first(question.get("topics")), _first(question.get("personas")))
    return key if any(key) else (str(question.get("persona_id") or "unknown"),)


def _arm_means(evaluations: Sequence[Record]) -> Dict[str, Any]:
    """The arms, delta and unpaired count of one group, rounded for display; None without a complete pair."""
    s = paired_summary(evaluations)
    return {
        "count": s.total,
        "unpaired": s.unpaired,
        "with_avg": None if not s.paired else round(s.with_mean, 1),
        "without_avg": None if not s.paired else round(s.without_mean, 1),
        "delta_avg": None if s.delta_mean is None or not s.paired else round(s.delta_mean, 1),
    }


def _count_cell(entry: Dict[str, Any]) -> str:
    """The question count, with the unpaired questions the arm means leave out, if any."""
    return str(entry["count"]) if not entry["unpaired"] else f"{entry['count']} ({entry['unpaired']} unpaired)"


def _complete_pairs(evaluations: Sequence[Record]) -> List[Record]:
    """The records scored in both arms: the questions the Overall statistics are computed over."""
    return [e for e in evaluations if e.score(CONTEXT) is not None and e.score(BASELINE) is not None]


def _unpaired_note(stats: Dict[str, Any]) -> List[str]:
    """A line saying what the overall means leave out; nothing when every question is paired."""
    overflow = stats.get("delta_overflow_questions", 0)
    pairs = "pair differs" if overflow == 1 else "pairs differ"
    note = [f"_No delta: {overflow} complete {pairs} by more than the float range._", ""] if overflow else []
    if not stats["unpaired_questions"]:
        return note
    if not stats["paired_questions"]:
        return [f"_No complete pairs: {stats['unpaired_questions']} unpaired questions, "
                "so no arm mean or delta is given._", ""]
    return [
        f"_Averages, min/max, delta and the top/bottom tables are over the {stats['paired_questions']} complete pairs; "
        f"{stats['unpaired_questions']} unpaired (scored in one arm only) left out._",
        "",
    ] + note
