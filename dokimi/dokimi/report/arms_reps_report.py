# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Render an ``arms_reps.v1`` pooled comparison (``arms run --reps N``) as Markdown."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from dokimi.report import fmt

_VERDICT_TEXT = {
    "differs": "differs",
    "within_noise": "within noise",
    "not_significant": "no difference shown",
    "inconclusive": "inconclusive",
}


def _num(x: Optional[float]) -> str:
    """A signed delta at one decimal; a small non-zero one keeps 2 significant digits, so it keeps its side of 0."""
    return fmt.ci_end(x)


def _floor(x: Optional[float]) -> str:
    """A noise floor, by the same rule as :func:`_num`, without the sign."""
    return fmt.ci_end(x).lstrip("+")


def _plain(x: Optional[float]) -> str:
    return fmt.DASH if x is None else f"{x:.1f}"


def _share(x: Optional[float]) -> str:
    return fmt.DASH if x is None else f"{x:.0%}"


def render_arms_reps_report(pooled: Dict[str, Any]) -> str:
    """The Markdown report of a pooled ``arms run --reps N``."""
    n = pooled["reps"]
    base = pooled["baseline_arm"]
    lines: List[str] = [
        f"# Arms comparison over {n} repetitions: {pooled.get('library_name') or ''}".rstrip(": "),
        "",
        f"_Each question is scored {n} times per arm. A question's delta is its arm score minus `{base}`, "
        "averaged over the reps; the paired sign-flip test runs over those question means (the question is "
        "the unit, not question x rep). The noise floor is the spread (max - min) of the per-rep mean deltas: "
        "a pooled delta no larger than it, or reps that disagree in sign, is reported as within noise._",
        "",
        "## Mean score per arm",
        "",
        "| Arm | " + " | ".join(f"rep {i + 1}" for i in range(n)) + " | mean |",
        "| --- | " + " | ".join("---:" for _ in range(n)) + " | ---: |",
    ]
    for arm, row in pooled["per_arm"].items():
        lines.append(f"| `{arm}` | " + " | ".join(_plain(m) for m in row["per_rep_mean"])
                     + f" | {_plain(row['mean'])} |")
    lines += [
        "",
        f"## Paired delta vs `{base}`",
        "",
        "| Arm | " + " | ".join(f"Δ rep {i + 1}" for i in range(n))
        + " | noise floor | Δ (pooled) | 95% CI | p (adj) | reps agree | questions agree | n | verdict |",
        "| --- | " + " | ".join("---:" for _ in range(n)) + " | ---: | ---: | :---: | ---: | :---: | ---: | ---: | --- |",
    ]
    for arm, cmp in pooled["comparisons"].items():
        test = cmp.get("test") or {}
        agree = cmp.get("rep_sign_agreement")
        lines.append(
            f"| `{arm}` | " + " | ".join(_num(d) for d in cmp["per_rep_delta"])
            + f" | {_floor(cmp.get('noise_floor'))} | {fmt.ci_end(test.get('delta_mean'))} | "
            f"{fmt.ci(test.get('ci_lo'), test.get('ci_hi'))} | {fmt.p_value(test.get('p_adjusted'))} | "
            f"{fmt.DASH if agree is None else ('yes' if agree else 'no')} | {_share(cmp.get('question_agreement'))} | "
            f"{test.get('n', 0)} | **{_VERDICT_TEXT.get(cmp['verdict'], cmp['verdict'])}** |"
        )
    if n < 2:
        lines += ["", "_One repetition gives no verdict: rerun with `--reps 2` or more._"]
    lines += ["", "## Per-question deltas", ""]
    for arm, cmp in pooled["comparisons"].items():
        lines += [f"### `{arm}`", "", "| Question | Δ per rep | Δ mean | same sign |", "| --- | --- | ---: | :---: |"]
        for q in cmp["questions"]:
            agree = q["agree"]
            lines.append(f"| {q['question_id']} | {', '.join(_num(d) for d in q['deltas'])} | "
                         f"{_num(q['delta_mean'])} | {fmt.DASH if agree is None else ('yes' if agree else 'no')} |")
        lines.append("")
    inputs = pooled.get("inputs") or []
    if inputs:
        lines += ["## Repetitions", "", *[f"- `{p}`" for p in inputs], ""]
    return "\n".join(lines)
