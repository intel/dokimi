# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression detection and classification."""

from __future__ import annotations

import math
from typing import Literal

from dokimi.gate._numbers import as_number
from dokimi.gate.verdict import Check, Verdict

Severity = Literal["OK", "WARN", "CRITICAL"]


def _classify_regression(
    delta: float, warn_threshold: float, critical_threshold: float
) -> Severity:
    """Classify a negative delta by threshold.

    Delta is expected to be negative for regressions.
    Thresholds are positive (how much drop is allowed). A NaN delta is no measurement the gate can pass,
    so it grades CRITICAL, as ``critical_bands`` treats NaN as a violation.
    """
    if math.isnan(delta):
        return "CRITICAL"
    if delta >= 0:
        return "OK"  # Improvement, not regression
    drop = abs(delta)
    if drop >= critical_threshold:
        return "CRITICAL"
    if drop >= warn_threshold:
        return "WARN"
    return "OK"


def _regression_check(
    name: str, delta: float, warn: float, critical: float, *, measured: bool = True
) -> Check:
    """One metric as a graded check: ``level`` is its OK/WARN/CRITICAL grade, ``threshold`` the
    ``(warn, critical)`` drops it is graded against. Regressions report: a CRITICAL one is a fail-severity
    check, which ``compare`` does not act on.
    ``measured`` is False when the diff did not carry the metric."""
    level = _classify_regression(delta, warn, critical)
    return Check(
        name=name,
        passed=level == "OK",
        value=delta,
        threshold=(warn, critical),
        message=f"{name} delta {delta:+.4f} graded {level}",
        # CRITICAL is a fail-severity check, so the verdict's status and flags read it as FAIL
        severity="fail" if level == "CRITICAL" else "warn",
        level=level,
        measured=measured,
    )


def detect_regressions(diff: dict, spec: dict) -> Verdict:
    """Analyze compare diff for regressions.

    Returns a Verdict whose first check is ``score``, followed by one check per metric present in the diff.
    A non-numeric or NaN threshold, or a non-numeric diff value, raises :class:`~dokimi.utils.InputError`; an
    infinite drop limit is accepted (it switches that grade off).
    """
    thresholds = spec.get("thresholds", {}).get("regressions", {})
    score_warn = as_number(thresholds.get("score_drop_warn", 0.03), "thresholds.regressions.score_drop_warn", threshold=True, allow_inf=True)
    score_crit = as_number(thresholds.get("score_drop_critical", 0.08), "thresholds.regressions.score_drop_critical", threshold=True, allow_inf=True)
    metric_warn = as_number(thresholds.get("metric_drop_warn", 0.05), "thresholds.regressions.metric_drop_warn", threshold=True, allow_inf=True)
    metric_crit = as_number(thresholds.get("metric_drop_critical", 0.12), "thresholds.regressions.metric_drop_critical", threshold=True, allow_inf=True)

    checks = [_regression_check("score", as_number(diff.get("score", 0.0), "diff score"), score_warn, score_crit,
                                measured="score" in diff)]

    metric_names = ["coverage", "freshness_lite", "readability", "example_pass_rate"]
    for name in metric_names:
        if name in diff:
            checks.append(_regression_check(name, as_number(diff[name], f"diff {name}"), metric_warn, metric_crit))

    return Verdict(checks=checks)
