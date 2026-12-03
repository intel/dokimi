#!/usr/bin/env python3
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
generate_report.py — Generate a documentation quality report from eval JSON.

Usage:
    python generate_report.py --eval results/onedal_final/eval/oneDAL.json \
                              --out results/onedal_final/reports/oneDAL_full.md

    python generate_report.py --eval results/onetbb_final/eval/oneTBB.json \
                              --out results/onetbb_final/reports/oneTBB_full.md
"""

import argparse
import json
import math
import os
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from dokimi.artifacts import save_artifact
from dokimi.atomic_write import write_bytes_in_place_or_atomic
from dokimi.process_io import text_file_bytes
# This module defines a local ``stats()`` helper, hence the ``eval_stats`` alias.
from dokimi.eval import stats as eval_stats
from dokimi.eval.arm_summary import mean_in_range
from dokimi.records import ASK, BASELINE, CONTEXT, Record, RecordError, record, records
from dokimi.report.stop_note import stop_note, with_stop

try:
    from zoneinfo import ZoneInfo
    _TZ: ZoneInfo | None = ZoneInfo("America/Los_Angeles")
except ImportError:
    _TZ = None


def significance_test(evals):
    """Sign-flip p, its inverted 95% interval and Cohen's d_z on (with_docs - without_docs) pairs.

    Delegates to :func:`dokimi.eval.stats.paired_test`, which is also
    what the arms and model-comparison reports use, so the three cannot drift
    apart: ``delta_std``/``cohens_d`` use the sample SD (n-1), and
    ``significant`` is ``p < 0.05`` on the one sign-flip test, whose interval
    excludes 0 exactly then. ``None`` with fewer than two pairs.

    ``significant`` stays ``None`` when there is no verdict (every pair tied,
    or the floor ``2 / 2**k`` over the k changed pairs is not below 0.05)
    rather than claiming "not significant"; ``n_changed`` shows which.
    """
    pairs = []
    for e in records(evals, kind="evaluations"):
        w, wo = e.score(CONTEXT), e.score(BASELINE)
        if w is not None and wo is not None:
            pairs.append((w, wo))
    result = eval_stats.paired_test([p[0] for p in pairs], [p[1] for p in pairs])
    if result is None:
        return None

    # No multiplicity correction on this path; see eval/stats.arm_significance.
    result.pop("p_adjusted", None)
    result.pop("significant_adjusted", None)
    return result


def _significance_or_refusal(evals) -> tuple[dict | None, list[str]]:
    """The significance test, or the lines that say a paired difference beyond the float range refused it."""
    try:
        return significance_test(evals), []
    except OverflowError as exc:
        return None, ["## Statistical Significance", f"_Not computed: {exc}._", ""]


def has_scores(e: Record) -> bool:
    return e.score(CONTEXT) is not None and e.score(BASELINE) is not None


def _score_cell(e: Record, condition: str):
    """The condition's aggregate as written, or ``N/A`` when it has none."""
    score = e.score(condition)
    return "N/A" if score is None else score


def _difficulty(e: Record, default):
    # Absent and null differ here, as they always have: a record without the key
    # prints ``default``, one with ``difficulty: null`` prints None.
    return e.raw.get("difficulty", default)


def stats(qs):
    """The arms and delta over the complete pairs (:func:`eval.stats.paired_summary`).

    ``count`` is every question in ``qs``, ``unpaired`` the ones left out of the means.
    Rounded here, once, for display: the delta is the difference of the unrounded means.
    """
    s = eval_stats.paired_summary(qs)
    return {
        "count": s.total,
        "valid": s.paired,
        "unpaired": s.unpaired,
        "with_avg": round(s.with_mean, 1),
        "without_avg": round(s.without_mean, 1),
        "delta_avg": None if s.delta_mean is None else round(s.delta_mean, 1),
        "improvements": s.improvements,
        "degradations": s.degradations,
        "neutral": s.neutral,
    }


def _count_cell(s: dict) -> str:
    """The question count, with the unpaired questions the arm means leave out, if any."""
    return str(s["count"]) if not s["unpaired"] else f'{s["count"]} ({s["unpaired"]} unpaired)'


def _unpaired_note(s: dict) -> list[str]:
    """A line saying what the Summary means leave out; nothing when every question is paired."""
    if not s["unpaired"]:
        return []
    if not s["valid"]:
        return [f'_No complete pairs: {s["unpaired"]} unpaired questions, so no arm mean or delta is given._', ""]
    return [
        f'_Arm means and delta are over the {s["valid"]} complete pairs; '
        f'{s["unpaired"]} unpaired (scored in one arm only) left out._',
        "",
    ]


def _summary_cells(st: dict) -> tuple[str, str, str]:
    """The context, baseline and delta cells of a Summary row: an em dash when no question is paired."""
    if not st["valid"]:
        return "—", "—", "—"
    if st["delta_avg"] is None:
        return str(st["with_avg"]), str(st["without_avg"]), "—"
    return str(st["with_avg"]), str(st["without_avg"]), f'**{st["delta_avg"]:+}**'


def _overall_line(st: dict) -> str:
    """The Overall delta bullet, or a note that no question is paired."""
    if not st["valid"]:
        return "- **Overall delta:** none — no complete pairs (a question scored in both arms), so there is no delta."
    if st["delta_avg"] is None:
        return "- **Overall delta:** none — a paired difference leaves the float range, so there is no delta."
    verdict = "context arm is helping." if st["delta_avg"] > 2 else "context arm is neutral or slightly harmful."
    return f'- **Overall delta: {st["delta_avg"]:+}** — {verdict}'


def _agreement_line(dyn: dict, static: dict) -> str:
    """The Dynamic vs Static bullet; no agreement is claimed when either set has no complete pair."""
    if not (dyn["valid"] and static["valid"]):
        return "- **Dynamic vs Static agreement:** none — a set has no complete pairs, so there is no delta to compare."
    if dyn["delta_avg"] is None or static["delta_avg"] is None:
        return "- **Dynamic vs Static agreement:** none — a set has no delta (a paired difference leaves the float range)."
    gap = abs(dyn["delta_avg"] - static["delta_avg"])
    verdict = "good consistency, benchmark is stable." if gap < 3 else "notable gap — investigate question quality."
    return f'- **Dynamic vs Static agreement:** {dyn["delta_avg"]:+} vs {static["delta_avg"]:+} — {verdict}'


def _delta_summary(st: dict) -> str:
    if not st["valid"]:
        return "   Delta: none (no complete pairs)"
    if st["delta_avg"] is None:
        return f"   Delta: none (a paired difference leaves the float range; with={st['with_avg']}, without={st['without_avg']})"
    return f"   Delta: {st['delta_avg']:+} (with={st['with_avg']}, without={st['without_avg']})"


def fmt_delta(d):
    if d is None:
        return "N/A"
    if isinstance(d, float):
        d = round(d, 1)
    return f"+{d}" if d > 0 else str(d)


def fmt_question(text: str | None) -> str:
    """Keep full question text, but make it markdown-table safe."""
    if text is None:
        return ""
    return str(text).replace("\n", " ").replace("|", "\\|").strip()


def detect_static_prefix(evals):
    """Detect the prefix used for static/golden questions (e.g. 'onedal-Q', 'onetbb-Q')."""
    ask_prefix = None
    for e in evals:
        qid = e.question_id
        # Static questions typically look like 'onedal-Q001', 'onetbb-Q001', etc.
        import re
        m = re.match(r"^([a-zA-Z]+-Q)\d+$", str(qid))
        if m:
            if e.expected_outcome != ASK:
                return m.group(1)
            ask_prefix = ask_prefix or m.group(1)
    return ask_prefix


def _is_static(prefix: str | None, e: Record) -> bool:
    """Whether ``e`` is a golden static question: its key starts with the detected static prefix."""
    return bool(prefix and e.key.startswith(prefix))


DIAG_MAP = {
    "docs_helped": "✅ Docs helped",
    "knowledge_sufficient": "🔵 Model knowledge sufficient",
    "empty_retrieval": "🔴 Empty retrieval",
    "low_relevance": "🟡 Low relevance",
    "below_rerank_threshold": "🟠 Below rerank threshold",
    "insufficient_data": "⚪ Insufficient data",
    "single_condition": "⚪ One condition (no delta)",
}

DIFFICULTY_ORDER = ["easy", "beginner", "intermediate", "medium", "advanced", "hard"]


def _answers_by_id(answers_path: str) -> dict[str, Record]:
    """The answers file next to an eval file, by question key, for the Q&A sidecar.

    A missing answers file means no answers in the sidecar. A record that cannot be
    read drops only itself, with a warning naming it.
    """
    from pathlib import Path

    try:
        data = json.loads(Path(answers_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    items = data.get("answers") if isinstance(data, dict) else data
    return answers_from_items(items, source=answers_path)


def answers_from_items(items: Any, *, source: str) -> dict[str, Record]:
    """Answers given in a list (an answers file's, or an arms artifact's own), by question key."""
    import sys

    if not isinstance(items, list):
        return {}
    out: dict[str, Record] = {}
    for i, item in enumerate(items):
        try:
            rec = record(item, source=f"{source} answers", index=i, kind="answers")
        except RecordError as exc:
            print(f"⚠ {exc}; its answers are left out of the Q&A sidecar", file=sys.stderr)
            continue
        out.setdefault(rec.key, rec)
    return out


def _load_eval(eval_path: str) -> dict:
    """The eval file's JSON object, or a RecordError naming the file."""
    try:
        with open(eval_path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        raise RecordError(f"cannot read {eval_path}: {exc}") from exc
    except ValueError as exc:  # not JSON, or not UTF-8
        raise RecordError(f"{eval_path} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("evaluations"), list):
        raise RecordError(f"{eval_path} is not a JSON object with an `evaluations` list")
    return data


def _sidecar_question_text(e: Record) -> str | None:
    """The record's question text, else its raw ``question_text`` when that is a string (a blank
    one stays ``""``); ``None`` when there is none or it is not text."""
    raw = e.raw.get("question_text")
    return e.question_text or (raw if isinstance(raw, str) else None)


def _write_qa_json(path: str, payload: dict) -> None:
    """Save the Q&A sidecar as a ``report_qa`` artifact, or raise a RecordError naming ``path``.

    A payload the schema refuses raises ``ArtifactValidationError``, the payload kept at ``<path>.rejected``.
    """
    try:
        save_artifact("report_qa", payload, path, ensure_ascii=False)  # people read it
    except OSError as exc:
        raise RecordError(f"cannot write {path}: {exc.strerror or exc}") from exc


def _sibling_answers_path(eval_path: str) -> str:
    """The answers file an eval file was judged from: its parent directory ``eval`` becomes ``answers``,
    for a relative, absolute or native path (``eval/demo.json`` as well as ``/x/eval/demo.json``)."""
    return re.sub(r"(^|[\\/])eval(?=[\\/][^\\/]*$)", r"\1answers", eval_path, count=1)


def _ask_note(count: int) -> list[str]:
    if not count:
        return []
    noun = "question" if count == 1 else "questions"
    return [f"_{count} ask {noun}, graded by the ask rubric, appear in their own section below._", ""]


def _ask_section(asks: Sequence[Record], conditions: Sequence[tuple[str, str]]) -> list[str]:
    if not asks:
        return []
    lines = ["## Ask questions (own rubric)", "", f"Questions: {len(asks)}", "",
             "| Condition | Scored | Mean |", "|---|---:|---:|"]
    for condition, label in conditions:
        scores = [score for row in asks if (score := row.score(condition)) is not None]
        mean = f"{mean_in_range(scores):.1f}" if scores else "N/A"
        lines.append(f"| {label} | {len(scores)} | {mean} |")
    labels = " | ".join(label for _, label in conditions)
    columns = "|".join("---:" for _ in conditions)
    lines += ["", f"| QID | {labels} | Question |", f"|---|{columns}|---|"]
    for row in asks:
        cells = " | ".join(str(_score_cell(row, condition)) for condition, _ in conditions)
        lines.append(f"| {row.question_id} | {cells} | {fmt_question(row.question_text)} |")
    return [*lines, ""]


@dataclass(frozen=True)
class _Report:
    """What the sections of one eval report read, computed once by :func:`_report_context`."""

    data: dict
    all_evals: list[Record]
    asks: list[Record]
    evals: list[Record]
    meta: Any
    library: str
    static_prefix: str | None
    static_qs: list[Record]
    dynamic_qs: list[Record]
    all_stats: dict
    static_stats: dict
    dyn_stats: dict
    diff_groups: dict
    valid_all: list[Record]


def _report_context(eval_path: str) -> _Report:
    data = _load_eval(eval_path)

    all_evals = records(data["evaluations"], source=eval_path, kind="evaluations")
    asks = [e for e in all_evals if e.expected_outcome == ASK]
    evals = [e for e in all_evals if e.expected_outcome != ASK]
    meta = data.get("run_metadata", {})
    library = os.path.basename(eval_path).replace(".json", "")

    static_prefix = detect_static_prefix(all_evals)
    static_qs = [e for e in evals if _is_static(static_prefix, e)]
    dynamic_qs = [e for e in evals if not _is_static(static_prefix, e)]

    all_stats = stats(evals)
    static_stats = stats(static_qs)
    dyn_stats = stats(dynamic_qs)

    diff_groups = defaultdict(list)
    for e in evals:
        diff_groups[_difficulty(e, "unknown")].append(e)

    valid_all = [
        e for e in evals
        if has_scores(e) and e.delta is not None and not math.isnan(e.delta)
    ]
    return _Report(
        data=data, all_evals=all_evals, asks=asks, evals=evals, meta=meta, library=library, static_prefix=static_prefix,
        static_qs=static_qs, dynamic_qs=dynamic_qs, all_stats=all_stats,
        static_stats=static_stats, dyn_stats=dyn_stats, diff_groups=diff_groups,
        valid_all=valid_all,
    )


def _source_label(r: _Report, e: Record) -> str:
    return "🔵 static" if _is_static(r.static_prefix, e) else "🟡 gen"


def _metric(sig: dict, key: str):
    """Render a metric, distinguishing "absent" from a real number.

    ``sig.get(key, "N/A")`` only defaults on a *missing key*; these keys
    are always present and may hold None, which would print "None".
    """
    value = sig.get(key)
    return "N/A" if value is None else value


def _header_section(r: _Report) -> list[str]:
    meta = r.meta
    return [
        f"# {r.library} Documentation Quality Report",
        f"_Generated: {datetime.now(tz=_TZ).strftime('%Y-%m-%d %H:%M %Z') if _TZ else datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}_",
        "",
        *stop_note(r.data),
        *_ask_note(len(r.asks)),
        "## Run Configuration",
        "| | |",
        "|---|---|",
        f'| Answer model | {meta.get("answer_model", "—")} ({meta.get("answer_provider", "—")}) |',
        f'| Judge model | {r.data.get("judge_model", "—")} ({r.data.get("judge_provider", "—")}) |',
        f'| Total questions | {r.all_stats["count"]} ({r.dyn_stats["count"]} dynamic + {r.static_stats["count"]} golden static) |',
        "",
    ]


def _legend_section() -> list[str]:
    return [
        "## How to Read This Report",
        "",
        "Each answer is scored **0–100** by the judge model across 5 dimensions: "
        "correctness, completeness, specificity, code quality, actionability. "
        "**Aggregate** is their weighted average.",
        "",
        "**Delta = context-arm score − baseline score**",
        "Positive = context helped. Zero/negative = model already knew the answer, or retrieved chunks were off-topic.",
        "",
        "| Question type | Description |",
        "|---|---|",
        "| 🔵 static (golden) | Hand-curated questions with known expected answers — highest signal |",
        "| 🟡 dynamic (generated) | Auto-generated from library docs and user personas |",
        "",
        "| Diagnosis | Meaning |",
        "|---|---|",
        "| ✅ Context helped | Delta > 0 — retrieved context improved the answer |",
        "| 🔵 Baseline sufficient | Delta ≤ 0 — model answered without extra context |",
        "| 🔴 Empty retrieval | No chunks retrieved |",
        "| 🟡 Low relevance | Retrieved chunks were off-topic |",
        "| ⚪ Insufficient data | Score or answer missing |",
        "",
    ]


def _summary_section(r: _Report) -> list[str]:
    return [
        "## Summary",
        "| Set | Count | Context arm | Baseline | Delta |",
        "|---|---:|---:|---:|---:|",
        f'| **All** | {_count_cell(r.all_stats)} | {" | ".join(_summary_cells(r.all_stats))} |',
        f'| Generated (dynamic) | {_count_cell(r.dyn_stats)} | {" | ".join(_summary_cells(r.dyn_stats))} |',
        f'| Golden (static) | {_count_cell(r.static_stats)} | {" | ".join(_summary_cells(r.static_stats))} |',
        "",
        *_unpaired_note(r.all_stats),
    ]


def _significance_section(r: _Report) -> list[str]:
    sig, refusal = _significance_or_refusal(r.evals)
    lines = list(refusal)
    if sig:
        sig_label = ("✅ **Statistically significant** (p < 0.05)" if sig.get("significant")
                     else "❌ **Not statistically significant** (p ≥ 0.05)" if sig.get("significant") is False
                     else "⚠️ Cannot determine (every pair tied, or too few "
                          "changed pairs for any p to reach 0.05)")
        # Use the band eval.stats already computed. Recomputing it here needed
        # abs(cohens_d), which raises on the None that a zero-variance sample
        # now reports, and could drift from stats.effect_label.
        effect_label = sig.get("effect", "unknown")
        lines += [
            "## Statistical Significance",
            f"_Is the delta ({sig['delta_mean']:+}) meaningful for n={sig['n']} questions?_",
            "",
            f"**Verdict: {sig_label}**",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Sign-flip p (two-sided) | {_metric(sig, 'p')} |",
            f"| Changed pairs (non-zero delta) | {sig['n_changed']} of {sig['n']} |",
            f"| Cohen's d (effect size) | {_metric(sig, 'cohens_d')} ({effect_label}) |",
            f"| 95% CI on the delta | [{'-inf' if sig['ci_lo'] is None else sig['ci_lo']}, "
            f"{'+inf' if sig['ci_hi'] is None else sig['ci_hi']}] ({_metric(sig, 'ci_method')}) |",
            f"| Delta mean ± std | {sig['delta_mean']:+} ± {sig['delta_std']} |",
            "",
        ]
    return lines


def _breakdown_section(r: _Report) -> list[str]:
    lines = [
        "## Breakdown: Dynamic vs Static",
        "| Set | Count | Context | Baseline | Delta | Improved | Degraded | Neutral |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, s in [
        ("Dynamic (generated)", r.dyn_stats),
        ("Golden (static)", r.static_stats),
        ("**Total**", r.all_stats),
    ]:
        lines.append(
            f'| {label} | {_count_cell(s)} | {" | ".join(_summary_cells(s))} '
            f'| {s["improvements"]} | {s["degradations"]} | {s["neutral"]} |'
        )
    lines.append("")
    return lines


def _difficulty_section(r: _Report) -> list[str]:
    lines = [
        "## Breakdown by Difficulty",
        "| Difficulty | Count | Context | Baseline | Delta | Improved | Degraded |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for d in DIFFICULTY_ORDER:
        if d in r.diff_groups:
            s = stats(r.diff_groups[d])
            lines.append(
                f'| {d} | {_count_cell(s)} | {" | ".join(_summary_cells(s))} '
                f'| {s["improvements"]} | {s["degradations"]} |'
            )
    lines.append("")
    return lines


def _diagnosis_section(r: _Report) -> list[str]:
    diag = Counter(
        e.diagnosis["label"]
        for e in r.evals
        if e.diagnosis is not None and "label" in e.diagnosis
    )
    total_diag = sum(diag.values())
    lines = [
        "## Diagnosis",
        "| Diagnosis | Count | Rate |",
        "|---|---:|---:|",
    ]
    for label, count in sorted(diag.items(), key=lambda x: -x[1]):
        name = DIAG_MAP.get(label, label)
        rate = round(count / total_diag * 100) if total_diag else 0
        lines.append(f"| {name} | {count} | {rate}% |")
    missing = r.all_stats["count"] - total_diag
    if missing > 0:
        lines.append(f"| ⚪ Insufficient data | {missing} | {round(missing/r.all_stats['count']*100)}% |")
    lines.append("")
    return lines


def _delta_rank_section(r: _Report, title: str, rows: list[Record]) -> list[str]:
    """A ranked table of questions by delta, the rows already in the order to show."""
    lines = [
        title,
        "| QID | Source | Delta | Context | Baseline | Difficulty | Question |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for e in rows:
        src = _source_label(r, e)
        q = fmt_question(e.question_text)
        delta = round(e.delta, 1) if isinstance(e.delta, float) else e.delta
        lines.append(
            f'| {e.question_id} | {src} | **{fmt_delta(delta)}** '
            f'| {e.score(CONTEXT)} | {e.score(BASELINE)} '
            f'| {_difficulty(e, "—")} | {q} |'
        )
    lines.append("")
    return lines


def _helped_section(r: _Report) -> list[str]:
    return _delta_rank_section(
        r, "## Top 15 — Context Helped Most",
        sorted(r.valid_all, key=lambda x: x.delta or 0, reverse=True)[:15],
    )


def _degradations_section(r: _Report) -> list[str]:
    return _delta_rank_section(
        r, "## Bottom 15 — Biggest Degradations",
        sorted(r.valid_all, key=lambda x: x.delta or 0)[:15],
    )


def _baseline_weak_section(r: _Report) -> list[str]:
    baseline_sorted = [e for e in r.evals if e.score(BASELINE) is not None]
    lines = [
        "## Baseline Weak Spots",
        "_Lowest absolute scores for the base model without retrieval context._",
        "",
        "| QID | Source | Baseline score | Context score | Difficulty | Question |",
        "|---|---|---:|---:|---|---|",
    ]
    for e in sorted(baseline_sorted, key=lambda x: x.score(BASELINE) or 0)[:15]:
        src = _source_label(r, e)
        lines.append(
            f'| {e.question_id} | {src} | **{e.score(BASELINE)}** | {_score_cell(e, CONTEXT)} '
            f'| {_difficulty(e, "—")} | {fmt_question(e.question_text)} |'
        )
    lines.append("")
    return lines


def _qa_table_section(title: str, qs: list[Record]) -> list[str]:
    lines = [
        title,
        "| QID | Difficulty | Context | Baseline | Delta | Question |",
        "|---|---|---:|---:|---:|---|",
    ]
    for e in sorted(qs, key=lambda x: (_difficulty(x, ""), x.key)):
        delta = e.delta
        rounded = round(delta, 1) if isinstance(delta, float) else delta
        lines.append(
            f'| {e.question_id} | {_difficulty(e, "—")} | {_score_cell(e, CONTEXT)} | {_score_cell(e, BASELINE)} '
            f'| {fmt_delta(rounded)} | {fmt_question(e.question_text)} |'
        )
    lines.append("")
    return lines


def _qa_static_section(r: _Report) -> list[str]:
    return _qa_table_section("## Full Q&A Table — Golden Static Questions", r.static_qs)


def _qa_dynamic_section(r: _Report) -> list[str]:
    return _qa_table_section("## Full Q&A Table — Dynamic Generated Questions", r.dynamic_qs)


def _recommendations_section(r: _Report) -> list[str]:
    return [
        "## Key Observations & Recommendations",
        "",
        _overall_line(r.all_stats),
        _agreement_line(r.dyn_stats, r.static_stats),
        f'- **Win rate:** {round(r.all_stats["improvements"]/r.all_stats["valid"]*100) if r.all_stats["valid"] else 0}% questions improved with context '
        f'({r.all_stats["improvements"]}/{r.all_stats["valid"]}).',
        f'- **Degradations:** {r.all_stats["degradations"]} questions '
        f'({round(r.all_stats["degradations"]/r.all_stats["valid"]*100) if r.all_stats["valid"] else 0}%).',
        "",
    ]


def _report_lines(r: _Report) -> list[str]:
    lines = []
    lines += _header_section(r)
    lines += _legend_section()
    lines += _summary_section(r)
    lines += _significance_section(r)
    lines += _breakdown_section(r)
    lines += _difficulty_section(r)
    lines += _diagnosis_section(r)
    lines += _helped_section(r)
    lines += _degradations_section(r)
    lines += _baseline_weak_section(r)
    lines += _qa_static_section(r)
    lines += _qa_dynamic_section(r)
    lines += _recommendations_section(r)
    lines += _ask_section(r.asks, [(CONTEXT, "Context arm"), (BASELINE, "Baseline")])
    return lines


def _answer_text(a: Record | None, condition: str):
    answer = a.answer(condition) if a is not None else None
    return answer.text if answer is not None else None


def _qa_records(r: _Report, answers_by_id: dict[str, Record]) -> list[dict]:
    """The Q&A sidecar's one row per question: its text, scores and both arms' answers."""
    qa_records = []
    for e in r.all_evals:
        a = answers_by_id.get(e.key)
        qa_records.append({
            "question_id": e.question_id,
            "question_text": _sidecar_question_text(e),
            "difficulty": e.difficulty,
            "source": "static" if _is_static(r.static_prefix, e) else "dynamic",
            "with_docs_score": e.score(CONTEXT),
            "without_docs_score": e.score(BASELINE),
            "delta": e.delta,
            **({"expected_outcome": ASK} if e.expected_outcome == ASK else {}),
            "with_docs_answer": _answer_text(a, CONTEXT),
            "without_docs_answer": _answer_text(a, BASELINE),
        })
    return qa_records


def generate_report(eval_path: str, out_path: str, qa_json_out: str | None = None):
    r = _report_context(eval_path)
    report = "\n".join(_report_lines(r))

    dir_path = os.path.dirname(out_path)
    if dir_path:
        os.makedirs(dir_path, exist_ok=True)
    write_bytes_in_place_or_atomic(out_path, text_file_bytes(report))

    # Sidecar JSON: questions + answers + scores
    if qa_json_out is None:
        qa_json_out = os.path.splitext(out_path)[0] + ".qa.json"

    answers_by_id = _answers_by_id(_sibling_answers_path(eval_path))
    qa_records = _qa_records(r, answers_by_id)
    _write_qa_json(qa_json_out, {
        "eval_path": eval_path,
        "report_path": out_path,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_metadata": with_stop(r.meta, r.data),
        "count": len(qa_records),
        "records": qa_records,
    })

    print(f"✅ Report written to: {out_path}")
    print(f"✅ Q&A JSON written to: {qa_json_out}")
    print(f"   Questions: {r.all_stats['count']} ({r.dyn_stats['count']} dynamic + {r.static_stats['count']} static)")
    print(_delta_summary(r.all_stats))
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Generate documentation quality report from eval JSON.")
    parser.add_argument("--eval", required=True, help="Path to eval JSON file")
    parser.add_argument("--out", required=True, help="Output path for the markdown report")
    parser.add_argument("--qa-json-out", default=None, help="Optional path for Q&A JSON export")
    args = parser.parse_args()
    generate_report(args.eval, args.out, args.qa_json_out)


if __name__ == "__main__":
    main()
