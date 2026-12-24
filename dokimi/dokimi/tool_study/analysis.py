# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Separate benchmark defects, observed contract violations and statistical estimates."""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import mean

from dokimi.eval.paired_proportion import paired_delta_ends
from dokimi.eval.pass_rate_interval import score_counts
from dokimi.eval.sign_flip import sign_flip_row
from dokimi.files import InputError

from .compare import compare, identity
from .contracts import graded, route


def _average(rows: list[dict], key: str) -> float | None:
    if not rows or any(r.get(key) is None for r in rows):
        return None
    return mean(r[key] for r in rows)


def describe(rows: list[dict]) -> dict:
    calls = [c for r in rows for c in r["calls"]]
    tokens = _average(rows, "tokens")
    turns = _average(rows, "turns")
    return {
        "attempts": len(rows),
        "answers_correct": sum(r["passed"] is True for r in rows),
        "successes": sum(graded(r)["passed"] is True for r in rows),
        "routes": dict(Counter(route(r) for r in rows if r.get("policy"))),
        "exposed": sum(r.get("exposed") is True for r in rows),
        "exposure_unknown": sum(r.get("exposed") is None for r in rows),
        "unavailable": sum(r.get("available") is False for r in rows),
        "availability_unknown": sum(r.get("available") is None for r in rows),
        "tokens_per_attempt": tokens, "mean_peak": _average(rows, "peak"),
        "turns_per_attempt": turns, "tokens_per_turn": tokens / turns if turns and tokens is not None else None,
        "help_per_attempt": sum(c["kind"] == "help" for c in calls) / len(rows) if rows else None,
        "help": dict(Counter(c.get("scope", "unknown") for c in calls if c["kind"] == "help")),
        "exit_2": sum(c.get("exit_code") == 2 for c in calls),
        "errors": dict(Counter(c.get("error", "unknown") for c in calls if c["ok"] is False)),
    }


def _estimate(left: list[dict], right: list[dict], field: str) -> dict | None:
    # First collapse repetitions and models of each task. Give each family one vote.
    values: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for a, b in zip(left, right, strict=True):
        if a.get(field) is None or b.get(field) is None:
            return None
        values[a.get("family", a["task"])][a["task"]].append((a[field], b[field]))
    if not values:
        return None
    sides = [[mean(mean(pair[i] for pair in task) for task in group.values())
              for group in values.values()] for i in (0, 1)]
    base, candidate = sides
    deltas = [b - a for a, b in zip(base, candidate, strict=True)]
    counts = score_counts(candidate, base) if field == "passed" else None
    result = sign_flip_row(deltas, exact=False, counts=counts)
    if counts is not None and counts[:2] == (0, 0) and len(deltas) > 1:
        gained, lost, pairs, method = counts
        result["lo"], result["hi"] = paired_delta_ends(gained, lost, pairs)
        result["method"] = method
    return {"families": len(values), "delta": mean(deltas), "ci95": [result["lo"], result["hi"]],
            "method": result["method"], "p": result["p"]}


def _decision(quality: dict | None, cost: dict | None, margin: float | None) -> str:
    if quality:
        lo, hi = quality["ci95"]
        if hi is not None and hi < 0:
            return "regression"
        if lo is not None and lo > 0:
            return "quality_improved"
        if margin is not None and lo is not None and lo > -margin / 100 and cost:
            upper = cost["ci95"][1]
            if upper is not None and upper < 0:
                return "efficiency_improved"
    return "inconclusive"


def _group(base: list[dict], candidate: list[dict], margin: float | None) -> dict:
    sides = [{identity(r): r for r in rows} for rows in (base, candidate)]
    left, right = sides
    keys = [k for k in sorted(left.keys() & right.keys())
            if all(graded(side[k])["passed"] is not None for side in sides)]
    a, b = [[side[k] for k in keys] for side in sides]
    quality = _estimate([graded(r) for r in a], [graded(r) for r in b], "passed")
    cost = _estimate(a, b, "tokens")
    status = _decision(quality, cost, margin)
    if len(keys) != len(left.keys() | right.keys()):
        status = "invalid_benchmark" if any("invalid_reason" in r for r in base + candidate) else "inconclusive"
    return {"status": status, "pairs": len(keys), "quality": quality, "input": cost,
            "baseline": describe(a), "candidate": describe(b)}


def analyze(base: dict, candidate: dict, required: list[str], margin: float | None) -> dict:
    if margin is not None and not 0 <= margin <= 100:
        raise InputError("--margin-pp must be between 0 and 100")
    report = compare(base, candidate)
    a, b = base["rows"], candidate["rows"]
    groups = sorted({r.get("cohort", "") for r in a + b})
    common = {r.get("cohort") for r in a} & {r.get("cohort") for r in b}
    missing = sorted(set(required) - common)
    invalid = {s["variant"]: [{"case": identity(r), "reason": r["invalid_reason"]}
                              for r in s["rows"] if "invalid_reason" in r] for s in (base, candidate)}
    result = _group(a, b, margin)
    if missing:
        result["status"] = "invalid_benchmark"
        report["status"] = "inconclusive"
    cohorts = {g: _group([r for r in a if r.get("cohort", "") == g],
                          [r for r in b if r.get("cohort", "") == g], margin) for g in groups}
    report["analysis"] = {**result, "margin_pp": margin, "missing_cohorts": missing, "invalid": invalid,
                          "cohorts": cohorts, "intervention": candidate.get("intervention")}
    return report


def study_check(base: dict, candidate: dict, required: list[str], margin: float | None,
                repeat: dict | None, require_improvement: bool) -> dict:
    """Preserve A/B metrics and check the candidate against both baseline runs."""
    report = analyze(base, candidate, required, margin)
    comparisons = [report]
    if repeat is not None:
        report["unchanged_repeat"] = analyze(base, repeat, required, margin)
        report["against_repeat"] = analyze(repeat, candidate, required, margin)
        comparisons.append(report["against_repeat"])
    statuses = {r["status"] for r in comparisons}
    effects = {r["analysis"]["status"] for r in comparisons}
    if "inconclusive" in statuses:
        report["status"] = "inconclusive"
    elif "regression" in statuses:
        report["status"] = "regression"
    elif require_improvement and effects not in ({"quality_improved"}, {"efficiency_improved"}):
        report["status"] = "inconclusive"
    return report
