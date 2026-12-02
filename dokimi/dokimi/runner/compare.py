# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Snapshot comparison logic."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from dokimi.gate.regression import detect_regressions
from dokimi.utils import InputError


_REQUIRED_SUMMARY_KEYS = {"docs", "score", "coverage", "freshness_lite", "readability"}


class CompareInputError(InputError):
    """A snapshot or spec that ``compare`` cannot read or that has the wrong shape."""


def _load_snapshot(path: Path, role: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:  # ValueError covers JSONDecodeError and bad UTF-8
        raise CompareInputError(f"Invalid {role} snapshot {path}: {exc}") from exc


def _check_summary(path: Path, payload: object, role: str) -> None:
    summary = payload.get("summary") if isinstance(payload, dict) else None
    if not isinstance(summary, dict):
        raise CompareInputError(f"Snapshot missing summary object: {path}")
    missing = _REQUIRED_SUMMARY_KEYS - set(summary.keys())
    # example_pass_rate is optional (may not be present in old snapshots)
    if missing:
        raise CompareInputError(f"Snapshot {path} missing summary keys: {sorted(missing)}")
    for key in sorted(_REQUIRED_SUMMARY_KEYS | {"example_pass_rate"}):
        value = summary.get(key)
        if key in summary and not _valid_number(key, value):
            kind = "a non-negative integer" if key == "docs" else "a finite number"
            raise CompareInputError(f"Invalid {role} snapshot {path}: summary `{key}` must be {kind}, got {value!r}")


def _valid_number(key: str, value: object) -> bool:
    if isinstance(value, bool):
        return False
    if key == "docs":
        return isinstance(value, int) and value >= 0
    return isinstance(value, (int, float)) and _is_finite(value)


def _is_finite(value: int | float) -> bool:
    """True for a finite number; an int too large for a float is not finite."""
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def compare_snapshots(base_path: Path, cand_path: Path, spec: dict | None = None) -> dict:
    """Compare two run snapshots and return summary and metric deltas."""
    base = _load_snapshot(base_path, "base")
    cand = _load_snapshot(cand_path, "candidate")

    for path, payload in ((base_path, base), (cand_path, cand)):
        _check_summary(path, payload, "base" if path == base_path else "candidate")

    diff = {
        "docs": cand["summary"]["docs"] - base["summary"]["docs"],
        "score": round(cand["summary"]["score"] - base["summary"]["score"], 4),
        "coverage": round(cand["summary"]["coverage"] - base["summary"]["coverage"], 4),
        "freshness_lite": round(cand["summary"]["freshness_lite"] - base["summary"]["freshness_lite"], 4),
        "readability": round(cand["summary"]["readability"] - base["summary"]["readability"], 4),
    }

    # Include example_pass_rate diff if both snapshots have it
    if "example_pass_rate" in base["summary"] and "example_pass_rate" in cand["summary"]:
        diff["example_pass_rate"] = round(
            cand["summary"]["example_pass_rate"] - base["summary"]["example_pass_rate"], 4
        )

    # A metric registered after these (docs/contributing-metric.md): a base without it counts as 0, so the diff shows it added.
    base_summary = base["summary"]
    for key, value in cand["summary"].items():
        if key == "example_pass_rate" or key in diff or not _valid_number(key, value):
            continue  # example_pass_rate is only diffed when both sides measured examples (above)
        before = base_summary.get(key, 0)
        if _valid_number(key, before):
            diff[key] = round(value - before, 4)

    result = {"base": base["summary"], "candidate": cand["summary"], "diff": diff}

    # Add regression analysis if spec provided
    if spec is not None:
        if not isinstance(spec, dict):
            raise CompareInputError("spec must be a dict (mapping)")
        regressions = detect_regressions(diff, spec)
        score = regressions.require("score")
        result["regressions"] = {
            "score": {
                "delta": score.value,
                "severity": score.level,
            },
            "metrics": [
                {"metric": c.name, "delta": c.value, "severity": c.level}
                for c in regressions.checks if c.name != "score"
            ],
            "has_warnings": regressions.has_warnings,
            "has_critical": regressions.has_critical,
        }

    return result
