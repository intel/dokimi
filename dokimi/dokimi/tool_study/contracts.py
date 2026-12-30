# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Score an explicit lookup contract separately from the returned answer."""

from __future__ import annotations

from itertools import takewhile

from dokimi.files import InputError


def first_choice(row: dict) -> dict | None:
    """First recognized operation, even if help came before it or its arguments failed."""
    if row.get("first_choice_ambiguous"):
        return None
    return next((c for c in row["calls"] if c["kind"] in ("target", "other")), None)


def labels(row: dict) -> tuple:
    return (row["split"], row["control"], row.get("cohort"), row.get("family", row["task"]), row.get("policy"))


def validate_rows(rows: list[dict]) -> None:
    families: dict[str, str] = {}
    for row in rows:
        family = row.get("family", row["task"])
        if families.setdefault(family, row["split"]) != row["split"]:
            raise InputError(f"split differs within family {family}")
        if row.get("policy") and row["control"]:
            raise InputError("a control cannot require a lookup")
        last = -1
        for call in row["calls"]:
            if "error" in call and call["ok"] is not False:
                raise InputError("an error requires a failed call")
            if "role" in call and call["kind"] != "target":
                raise InputError("a lookup role requires a target call")
            if "turn" in call:
                if call["turn"] < last:
                    raise InputError("calls must be in turn order")
                last = call["turn"]


def route(row: dict) -> str | None:
    """Only require a path the task explicitly prescribes. Same-turn calls are concurrent."""
    if not row.get("policy"):
        return None
    calls = [c for c in row["calls"] if c["kind"] == "target"]
    if any("role" not in c for c in calls):
        return "unknown"
    if not calls or calls[0]["role"] != "requested":
        return "skipped_request"
    first = calls[0]
    alternatives = [c for c in calls if c["role"] != "requested"]
    if alternatives and (row["policy"] == "forbidden" or any(c["role"] != "fallback" for c in alternatives)):
        return "unauthorized_fallback"
    if row["policy"] == "forbidden":
        return "satisfied"
    requested = takewhile(lambda call: call["role"] == "requested", calls)
    result = next((call for call in requested if call.get("error") != "timeout"), first)
    return _conditional(result, alternatives)


def _conditional(first: dict, alternatives: list[dict]) -> str:
    if first["ok"] is None or (not first["ok"] and "error" not in first):
        return "unknown"
    if first.get("error") != "not_found":
        return "unauthorized_fallback" if alternatives else "satisfied"
    if not alternatives:
        return "missing_fallback"
    if "turn" not in first or "turn" not in alternatives[0]:
        return "unknown"
    if alternatives[0]["turn"] <= first["turn"]:
        return "early_fallback"
    return "satisfied"


def graded(row: dict) -> dict:
    outcome = route(row)
    if "invalid_reason" in row or outcome == "unknown" or row["passed"] is None:
        return {**row, "passed": None}
    if outcome and outcome != "satisfied":
        return {**row, "passed": False}
    return row
