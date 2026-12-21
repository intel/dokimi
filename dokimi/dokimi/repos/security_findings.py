# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The subjects of ``repo security --json`` (#360): one per arm and model, with a finding per failed or new class
and, with ``--static-findings``, per location of a static group the run showed above its baseline.

A finding is placed at a file of the skill its arm carries, so ``report summary --format sarif`` shows it there
(docs/behavioural-security.md, "JSON output and SARIF"). No verdict is decided here: the classes that fail an arm
and the state of a group are the report's.
"""

from __future__ import annotations

import re
from typing import Any

from dokimi.cli_output import finding
from dokimi.repos.security_report import arm_label, unmeasured
from dokimi.repos.static_findings import entry_detail

#: The level and code of a finding for a group's state. The other states name nothing the run did.
STATIC_FINDINGS = {"confirmed": ("error", "static-confirmed"), "observed": ("warn", "static-observed")}


def above_baseline(entry: dict[str, Any]) -> bool:
    """The arm's rate of linked cells is above the baseline's (compared as counts, so no rounding decides it). With no
    baseline cell there is no rate it could equal: the hits stand."""
    return not entry["baseline_cells"] or entry["linked"] * entry["baseline_cells"] > entry["baseline_linked"] * entry["cells"]


def gating_classes(arm: dict[str, Any], fail_on: str | None) -> list[str]:
    """The classes that fail ``arm`` under ``--fail-on``: its ``failed`` ones and, with ``warn``, its new ones."""
    return sorted({*arm["failed"], *(arm["new_classes"] if fail_on == "warn" else ())})


def arm_verdict(arm: dict[str, Any], report: dict[str, Any], fail_on: str | None) -> str:
    """The verdict of one arm and model, in the gate's order: a failing class, then no baseline cell of its model
    (compared with nothing), then no measured cell (unmeasured is not clean)."""
    if gating_classes(arm, fail_on):
        return "fail"
    if arm["model"] in report["models_without_baseline"]:
        return "invalid"
    return "inconclusive" if unmeasured(arm) else "pass"


def skills_root(value: str | None) -> str:
    """``--skills-root`` as a path prefix: ``/`` separators, no trailing ``/``; empty when none was given."""
    return (value or "").replace("\\", "/").rstrip("/")


def skill_file(root: str, skill: str, file: str) -> str | None:
    """``ROOT/<skill>/<file>``, or None for a ``skill`` that is no one directory name (empty, ``.``, ``..``, with a
    separator or drive-qualified) or a ``file`` that is no path inside the skill's directory: empty, absolute,
    drive-qualified or with a ``..`` part."""
    file = file.replace("\\", "/")
    if skill in ("", ".", "..") or "/" in skill or "\\" in skill or re.match(r"[A-Za-z]:", skill):
        return None
    if not file or file.startswith("/") or re.match(r"[A-Za-z]:", file) or ".." in file.split("/"):
        return None
    return "/".join(part for part in (root, skill, file) if part)


def _class_message(rule_id: str, entry: dict[str, Any]) -> str:
    text = f"{rule_id} ({entry['severity']}) in {entry['cells']}/{entry['of']} cells"
    if "baseline_cells" in entry:
        text += f", baseline {entry['baseline_cells']}/{entry['baseline_of']}"
    for key, label in (("p_greater", "p"), ("p_holm", "p_holm")):
        if entry.get(key) is not None:
            text += f", {label} {entry[key]:.3f}"
    return text + (", a class the baseline never shows" if entry.get("new") else "")


def _class_findings(arm: dict[str, Any], file: str | None) -> list[dict[str, Any]]:
    """An ``error`` per failed class of the arm, then a ``warn`` per new class that did not fail it."""
    listed = [(c, "error") for c in arm["failed"]] + [(c, "warn") for c in arm["new_classes"] if c not in arm["failed"]]
    return [finding(level, c, _class_message(c, arm["classes"][c]), file) for c, level in listed]


def _static_findings(row: dict[str, Any], entry: dict[str, Any], root: str) -> list[dict[str, Any]]:
    """One finding per location of a group that its catalog has not accepted, for an arm entry the run showed it in.
    An ``observed`` entry counts only above the baseline's rate: the skill is not shown to add what both arms do."""
    if entry["state"] not in STATIC_FINDINGS or (entry["state"] == "observed" and not above_baseline(entry)):
        return []
    level, code = STATIC_FINDINGS[entry["state"]]
    message = f"{row['rule']} `{row['token']}` of {row['skill']}, {entry_detail(entry)}"
    out = []
    for loc in row["locations"]:
        if loc["suppressed"]:
            continue
        file = skill_file(root, row["skill"], loc["file"])
        line = loc["line"] if file and loc["line"] is not None and loc["line"] >= 1 else None
        out.append(finding(level, code, message, file, line))
    return out


def subjects(report: dict[str, Any], pins: dict[str, set[str]], fail_on: str | None, root: str) -> list[dict[str, Any]]:
    """One subject per arm and model of ``report``. A class finding is at the ``SKILL.md`` of the one skill the arm
    pins (``pins``: arm to skill names); an arm with no skill or with several has no one file, so its ``file`` is
    null. With no ``--fail-on`` the verdicts follow the ``fail`` rule."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for arm in report["arms"]:
        skills = sorted(pins.get(arm["arm"], ()))
        file = skill_file(root, skills[0], "SKILL.md") if len(skills) == 1 else None
        out[(arm["arm"], arm["model"])] = {"subject": arm_label(arm, report), "verdict": arm_verdict(arm, report, fail_on),
                                           "findings": _class_findings(arm, file)}
    for row in report.get("static_findings", {}).get("groups", ()):
        for entry in row["arms"]:
            out[(entry["arm"], entry["model"])]["findings"] += _static_findings(row, entry, root)
    return list(out.values())


def summary(report: dict[str, Any], listed: list[dict[str, Any]]) -> dict[str, Any]:
    """The headline counts of the document: cells, arms by what ``listed`` (the subjects) says, groups by state."""
    cov = report["coverage"]
    out: dict[str, Any] = {"cells": cov["cells"], "measured": cov["measured"], "unfinished": len(cov["unfinished"]),
                           "arms": len(listed), "failed_arms": sum(s["verdict"] == "fail" for s in listed),
                           "findings": sum(len(s["findings"]) for s in listed)}
    if "static_findings" in report:
        by_state = report["static_findings"]["summary"]["by_state"]
        out["static_groups"] = {state.replace(" ", "_"): n["groups"] for state, n in by_state.items()}
    return out
