# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Paired accounting and selection on training tasks only."""

from __future__ import annotations

import json
import math
from statistics import median

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.files import InputError, read_json_input

from .contracts import first_choice, graded, labels, route, validate_rows

RESOURCES = ("tokens", "cost_usd", "output", "seconds", "turns")


def identity(row: dict) -> tuple[str, str, int]:
    return row["task"], row["model"], row["rep"]


def checked(study: dict) -> dict:
    try:
        validate_artifact("tool_study", study)
    except ArtifactValidationError as exc:
        raise InputError(str(exc)) from exc
    seen = set()
    validate_rows(study["rows"])
    tasks: dict[str, tuple] = {}
    for row in study["rows"]:
        key = identity(row)
        if key in seen:
            raise InputError(f"duplicate task, model and repeat: {key}")
        seen.add(key)
        label = labels(row)
        if tasks.setdefault(key[0], label) != label:
            raise InputError(f"split, control, cohort, family or policy changed for task {key[0]}")
        for field in ("seconds", "cost_usd"):
            if row.get(field) is not None and not math.isfinite(row[field]):
                raise InputError(f"nonfinite {field} for {key}")
    return study


def load(path: str) -> dict:
    study = read_json_input(path)
    if not isinstance(study, dict):
        raise InputError(f"{path}: expected a tool_study.v1 object")
    return checked(study)


def _per_success(rows: list[dict], field: str, successes: int) -> float | None:
    if not successes or any(r.get(field) is None for r in rows):
        return None
    return sum(r[field] for r in rows) / successes


def _first(row: dict) -> int | None:
    return next((i for i, c in enumerate(row["calls"], 1) if c["kind"] == "target" and c["ok"]), None)


def metrics(rows: list[dict]) -> dict:
    measured = [r for r in rows if r["passed"] is not None]
    successes = sum(r["passed"] for r in measured)
    calls = [c for r in measured for c in r["calls"]]
    first = [i for r in measured if not r["control"] and (i := _first(r)) is not None]
    choices = [call["kind"] for r in measured if not r["control"] and (call := first_choice(r))]
    return {
        "first_target": choices.count("target"), "first_other": choices.count("other"),
        "attempts": len(rows), "ungraded": len(rows) - len(measured), "successes": successes,
        "pass_rate": successes / len(measured) if measured else None,
        "controls": sum(r["control"] for r in measured),
        "overcalls": sum(r["control"] and bool(r["calls"]) for r in measured),
        "successful_target_runs": len(first), "median_first_successful_call": median(first) if first else None,
        "calls": len(calls), "help_calls": sum(c["kind"] == "help" for c in calls),
        "failed_calls": sum(c["ok"] is False for c in calls),
        "missing_tokens": sum(r.get("tokens") is None for r in rows),
        "skipped_shell_commands": sum(r.get("skipped_shell_commands", 0) for r in rows),
        **{f"{key}_per_success": _per_success(rows, key, successes)
           for key in RESOURCES},
    }


def benchmark(study: dict) -> dict:
    rows = [graded(r) for r in study["rows"]]
    return {**{k: study[k] for k in ("variant", "interface", "protocol")},
            "all": metrics(rows),
            "models": {model: metrics([r for r in rows if r["model"] == model])
                       for model in sorted({r["model"] for r in rows})}}


def _delta(pairs: list[tuple[dict, dict]], key: str) -> dict:
    values = [100 * (b[key] / a[key] - 1) for a, b in pairs if a.get(key) and b.get(key) is not None]
    return {"n": len(values), "median_pct": median(values) if values else None}


def _compare_rows(rows: list[dict], others: list[dict]) -> dict:
    left = {identity(r): graded(r) for r in rows}
    right = {identity(r): graded(r) for r in others}
    matched = [(left[k], right[k]) for k in sorted(left.keys() & right.keys())]
    pairs = [(a, b) for a, b in matched if a["passed"] is not None and b["passed"] is not None]
    common = [(a, b) for a, b in pairs if a["passed"] and b["passed"]]
    return {
        "unpaired": sorted(left.keys() ^ right.keys()),
        "ungraded": [identity(a) for a, b in matched if a["passed"] is None or b["passed"] is None],
        "pairs": len(pairs), "common_successes": len(common),
        "gains": [identity(a) for a, b in pairs if not a["passed"] and b["passed"]],
        "losses": [identity(a) for a, b in pairs if a["passed"] and not b["passed"]],
        "new_overcalls": [identity(a) for a, b in pairs if a["control"] and not a["calls"] and b["calls"]],
        **({"violations": [{"case": identity(b), "route": route(b)} for _, b in pairs
                           if route(b) not in (None, "satisfied")]} if any("policy" in r for r in others) else {}),
        "tokens": _delta(common, "tokens"), "peak": _delta(common, "peak"),
        "baseline": metrics([a for a, _ in pairs]), "candidate": metrics([b for _, b in pairs]),
    }


def _outage_only_models(rows: list[dict]) -> set[str]:
    observed = {row["model"] for row in rows if row.get("invalid_reason") != "agent outage"}
    return {row["model"] for row in rows} - observed


def _protocol_for_observed_models(study: dict, unavailable: set[str]) -> tuple | None:
    """Limit a collector protocol to models with execution evidence in both arms."""
    outages = {row["model"] for row in study["rows"] if row.get("invalid_reason") == "agent outage"}
    try:
        data = json.loads(study["protocol"])
        if not isinstance(data, list):
            return None
        operation, codes, executions, converter = data
        if not isinstance(operation, str) or not isinstance(codes, list) or not isinstance(executions, list):
            return None
        observed = []
        for execution in executions:
            fields = json.loads(execution)
            if not isinstance(fields, list) or len(fields) != 4 or not isinstance(fields[0], str):
                return None
            model, resolved, _, _ = fields
            if model in unavailable or (model in outages and resolved is None):
                continue
            observed.append(execution)
    except (ValueError, TypeError, RecursionError):
        return None
    return operation, codes, observed, converter


def _same_protocol(base: dict, candidate: dict) -> bool:
    if base["protocol"] == candidate["protocol"]:
        return True
    if not any(row.get("invalid_reason") == "agent outage" for study in (base, candidate) for row in study["rows"]):
        return False
    unavailable = _outage_only_models(base["rows"]) | _outage_only_models(candidate["rows"])
    left = _protocol_for_observed_models(base, unavailable)
    return left is not None and left == _protocol_for_observed_models(candidate, unavailable)


def compare(base: dict, candidate: dict) -> dict:
    if not _same_protocol(base, candidate):
        raise InputError("protocol differs between studies")
    if base["interface"] != candidate["interface"]:
        raise InputError("interface differs between studies")
    if base["variant"] == candidate["variant"]:
        raise InputError("use distinct variant names")
    tasks = {r["task"]: labels(r) for r in base["rows"]}
    for r in candidate["rows"]:
        if r["task"] in tasks and tasks[r["task"]] != labels(r):
            raise InputError(f"split, control, cohort, family or policy differs for {r['task']}")
    result = _compare_rows(base["rows"], candidate["rows"])
    models = sorted({r["model"] for study in (base, candidate) for r in study["rows"]})
    by_model = {m: _compare_rows([r for r in base["rows"] if r["model"] == m],
                                 [r for r in candidate["rows"] if r["model"] == m]) for m in models}
    return {"protocol": base["protocol"], "variants": [base["variant"], candidate["variant"]],
            **result, "status": _status(result), "models": by_model}


def _observed_regression(report: dict) -> bool:
    return bool(report["losses"] or report["new_overcalls"] or report.get("violations"))


def _status(report: dict) -> str:
    if report["unpaired"] or report["ungraded"] or not report["pairs"]:
        return "inconclusive"
    if _observed_regression(report):
        return "regression"
    return "no_observed_regression"


def _split(study: dict, split: str) -> dict:
    return {**study, "rows": [r for r in study["rows"] if r["split"] == split]}


def _rank(report: dict, resource: str) -> tuple[int, float]:
    side = report["candidate"]
    value = side[f"{resource}_per_success"]
    return -side["successes"], value if value is not None else math.inf


def saves_input(value: float, baseline: float) -> bool:
    return math.isfinite(value) and math.isfinite(baseline) and value < baseline


def _improves(report: dict, resource: str) -> bool:
    reference = report["baseline"][f"{resource}_per_success"]
    return bool(report["gains"]) or (reference is not None and saves_input(_rank(report, resource)[1], reference))


def _select(trials: list[tuple[dict, dict]], resource: str) -> dict | None:
    eligible = [(r, c) for r, c in trials if r["status"] == "no_observed_regression" and _improves(r, resource)]
    if not eligible:
        return None
    return min(eligible, key=lambda item: _rank(item[0], resource))[1]


def optimize(base: dict, candidates: list[dict], tie_breaker: str = "tokens") -> dict:
    """Prefer verified solves, then lower resource use per success. Never tune on holdout."""
    if tie_breaker not in RESOURCES:
        raise InputError(f"unknown tie breaker: {tie_breaker}")
    if len({c["variant"] for c in candidates}) != len(candidates):
        raise InputError("duplicate candidate name")
    train = _split(base, "train")
    holdout = _split(base, "holdout")
    if not train["rows"] or not holdout["rows"]:
        raise InputError("optimization requires train and holdout tasks")
    for candidate in candidates:
        validate_rows(base["rows"] + candidate["rows"])
    trials = [(compare(train, _split(c, "train")), c) for c in candidates]
    selected = _select(trials, tie_breaker)
    result = {"training": [r for r, _ in trials], "selected": None, "holdout": None,
              "tie_breaker": tie_breaker, "status": "inconclusive"}
    if selected is None:
        return result
    report = compare(holdout, _split(selected, "holdout"))
    status = "regression" if _observed_regression(report) else report["status"]
    if status == "no_observed_regression" and not _improves(report, tie_breaker):
        status = "inconclusive"
    return {**result, "selected": selected["variant"], "holdout": report, "status": status}
