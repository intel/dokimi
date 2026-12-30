# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Build the checklist ladder, release gate and ordered fixes from recorded evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from os.path import relpath
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import quote

from dokimi.agent_run.scoring import usage_summary
from dokimi.files import InputError

from .findings import UNSCORED, blocks_release_action, same_context
from .visibility import meets_choice_threshold, visibility_actions

_NAMES = (
    "Install and run as pasted", "Retire loudly", "Listings point home", "Put the answer up front",
    "Build and keep agent evals", "Pass the agent test", "Ship helpers only if they help",
    "Watch the visibility scans", "Fix the pages AI cites", "Answer the questions agents ask",
    "Compete for the answer", "Build topical authority",
)
_FIXES = (
    "Fix the documented install and quickstart", "Mark retired assets and point to their successors",
    "Correct listing metadata and links", "Publish the current answer in page openings and Markdown",
    "Add coverage and verify both checker controls", "Re-run the agent test and address checker failures",
    "Test shipping helpers and fix or remove ones with a negative effect", "Run a web-enabled visibility scan",
    "Fix sources behind wrong answers and verify index freshness", "Publish and verify pages for uncovered questions",
    "Record competitor share and verify content plans for lost questions", "Measure cited sources and Choice across quarters",
)
_LEVELS = ((1, 2, 3, 4), (5, 6), (7,), (8, 9), (10, 11), (12,))
_AGENT_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}


@dataclass(frozen=True)
class Evidence:
    data: dict[str, Any] = field(default_factory=dict)
    record: str | None = None


@dataclass(frozen=True)
class Inputs:
    product: str
    profile: str
    component: str | None = None
    release: Evidence = field(default_factory=Evidence)
    coverage: Evidence = field(default_factory=Evidence)
    agents: Evidence = field(default_factory=Evidence)
    choice: Evidence = field(default_factory=Evidence)
    past: tuple[Evidence, ...] = ()
    historical: dict[int, tuple[str, str, str]] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    pilot: bool = False
    findings: Evidence = field(default_factory=Evidence)


def build(inputs: Inputs) -> dict[str, Any]:
    rows = [_empty(number) for number in range(1, 13)]
    for number, status in inputs.release.data.get("actions", {}).items():
        n = int(number)
        fails = [item["item"] for item in inputs.release.data.get("items", []) if item["action"] == n and item["status"] == status]
        _apply(rows, n, status, ", ".join(fails) or status, inputs.release.record)
    _evals(rows, inputs.coverage)
    usage = _usage(rows, inputs.agents, inputs.component, pilot=inputs.pilot)
    _helpers(rows, inputs.agents, inputs.component)
    choice = visibility_actions(inputs.choice.data, inputs.component, [record.data for record in inputs.past])
    for n, status, measurement in choice["actions"]:
        _apply(rows, n, status, measurement, inputs.choice.record)
    if (previous_index := choice["previous_index"]) is not None and (record := inputs.past[previous_index].record):
        rows[11]["related_records"] = [record]
    for n, (status, measurement, record) in inputs.historical.items():
        if rows[n - 1]["status"] == "NOT RUN":
            _apply(rows, n, status, measurement, record)
    _findings(rows, inputs)
    selected_choice = choice["web"] if choice["web"] is not None or not inputs.pilot else choice["training"]
    release = _release_flag(rows, choice["web"])
    level = _level(rows)
    eligible = inputs.release.data.get("badge_eligible") is not False
    badge = _badge(level, release, usage, selected_choice) if eligible else "Diagnostic profile · Badge excluded"
    return {
        "product": inputs.product, "profile": inputs.profile, "component": inputs.component,
        "observed_at": inputs.choice.data.get("observed_at") or datetime.now(timezone.utc).isoformat(),
        **({"badge_eligible": eligible} if "badge_eligible" in inputs.release.data else {}),
        "level": level, "release": release, "usage": usage, "choice": selected_choice,
        "choice_modes": {key: choice[key] for key in ("training", "web")}, "badge": badge, "actions": rows,
        **({"findings_record": inputs.findings.record} if inputs.findings.record else {}),
        "points": sum(row["status"] == "PASS" for row in rows), "notes": list(inputs.notes),
        "fixes": [{"action": row["action"], "text": _FIXES[row["action"] - 1], "status": row["status"]}
                  for row in rows if row["status"] != "PASS"],
    }


def _empty(number: int) -> dict[str, Any]:
    return {"action": number, "name": _NAMES[number - 1], "status": "NOT RUN", "measurement": "No evidence supplied", "record": None}


def _findings(rows: list[dict[str, Any]], inputs: Inputs) -> None:
    if not inputs.findings.data:
        return
    if not same_context(vars(inputs), inputs.findings.data):
        raise InputError("findings must match the scorecard product, profile and component")
    for finding in inputs.findings.data["findings"]:
        if finding["type"] not in UNSCORED:
            row = rows[finding["action"] - 1]
            row.setdefault("findings", []).append(finding["id"])
            if blocks_release_action(finding):
                if row["status"] == "NOT RUN":
                    row["measurement"] = finding["symptom"]
                row.update(status="FAIL", record=row["record"] or inputs.findings.record)


def _apply(rows: list[dict[str, Any]], n: int, status: str, measurement: str, record: str | None) -> None:
    row = rows[n - 1]
    if status == "INCONCLUSIVE" or (status == "PASS" and not record):
        status = "OPEN"
    row.update(status=status, measurement=measurement, record=record)


def _evals(rows: list[dict[str, Any]], evidence: Evidence) -> None:
    if not evidence.data:
        return
    problems = evidence.data.get("problems")  # a superseded eval_coverage.v1 report still carries them
    if problems:
        _apply(rows, 5, "OPEN", f"Invalid coverage evidence ({len(problems)} needs label errors)", evidence.record)
        return
    mapper = evidence.data.get("mapper", {})
    if mapper.get("stopped") or mapper.get("unmapped"):
        _apply(rows, 5, "OPEN", "Partial eval coverage evidence", evidence.record)
        return
    from dokimi.eval_coverage import exact_shares

    weighted = exact_shares(evidence.data)["weighted"]
    controls = evidence.data.get("controls")
    status = "OPEN" if not controls or weighted is None else "PASS" if weighted >= 0.7 else "FAIL"
    measurement = "Weighted coverage unavailable" if weighted is None else f"Weighted coverage {weighted:.1%}"
    if controls:
        mix = controls.get("source_mix", {})
        measurement += "; " + ", ".join(f"{tag} {count}" for tag, count in mix.items())
        if controls.get("mostly_synthetic"):
            measurement += " (mostly synthetic)"
    if not controls:
        measurement += "; both-control evidence missing"
    _apply(rows, 5, status, measurement, evidence.record)


def _usage(rows: list[dict[str, Any]], evidence: Evidence, component: str | None, *, pilot: bool) -> list[dict[str, Any]]:
    if not evidence.data:
        return []
    sessions = evidence.data["sessions"]
    if component:
        sessions = [r for r in sessions if r.get("component") == component]
    repeats = evidence.data["repeats"]
    current = usage_summary(sessions, repeats)
    baselines = [r for r in current if r["arm"] == "base"]
    if baselines:
        _apply(rows, 6, _usage_status(baselines), _usage_measurement(baselines), evidence.record)
    if pilot and evidence.data["mode"] == "replay":
        history = [r for r in usage_summary(sessions, repeats, pilot=True) if r["arm"] == "base"]
        by_agent = {(r["agent"], r["model"]): r["usage"] for r in history}
        baselines = [{**r, "pilot_usage": by_agent[r["agent"], r["model"]]} for r in baselines]
    return baselines


def _usage_status(rows: list[dict[str, Any]]) -> str:
    if any((r["false_success_rate"] or 0) > 0.1 or (r["usage"] is not None and r["usage"] < 8.0) for r in rows):
        return "FAIL"
    return "OPEN" if any(r["usage"] is None or r["false_success_rate"] is None for r in rows) else "PASS"


def _usage_measurement(rows: list[dict[str, Any]]) -> str:
    parts = []
    for row in rows:
        name = _AGENT_NAMES.get(row["agent"], row["agent"])
        score = f"{row['usage']:.1f}" if row["usage"] is not None else "inconclusive"
        parts.append(f"{name} {score}, {row['passes'] + row['fails']}/{row['planned']} sessions, "
                     f"{row['false_successes']}/{row['claimed']} false successes")
    return "; ".join(parts)


def _helpers(rows: list[dict[str, Any]], evidence: Evidence, component: str | None) -> None:
    helpers = evidence.data.get("helpers")
    if not helpers:
        return
    sessions, repeats = evidence.data["sessions"], evidence.data["repeats"]
    if component:
        from dokimi.agent_run.helpers import Helper, helper_effects

        sessions = [r for r in sessions if r.get("component") == component]
        names = {r["arm"] for r in sessions} - {"base"}
        if sessions:
            helpers = helper_effects(sessions, tuple(Helper(name, Path()) for name in sorted(names)), repeats)
        else:
            return
    comparisons = helpers["comparisons"]
    measurement = helpers.get("reason") or "; ".join(_effect(row, sessions, repeats) for row in comparisons)
    _apply(rows, 7, helpers["status"], measurement, evidence.record)


def _effect(row: dict[str, Any], sessions: list[dict[str, Any]], repeats: int) -> str:
    delta = f"{row['effect']:+.2f}" if row["effect"] is not None else "inconclusive"
    text = f"{row['helper']} on {_AGENT_NAMES.get(row['agent'], row['agent'])} {delta}"
    before, after = row.get("base_usage"), row.get("helper_usage")
    detail = [f"{before:.2f} to {after:.2f}"] if before is not None and after is not None else []
    if passed := _pair_passes(row, sessions, repeats):
        detail.append(passed)
    return f"{text} ({'; '.join(detail)})" if detail else text


def _pair_passes(row: dict[str, Any], sessions: list[dict[str, Any]], repeats: int) -> str | None:
    """Both arms' passes over the pairs behind a comparison; None when the record has no such helper session."""
    from dokimi.agent_run.helpers import paired_usage

    agent = row["agent"], row.get("model")
    if not any((s["arm"], s["agent"], s["model"]) == (row["helper"], *agent) for s in sessions):
        return None
    # mutation-ok[flip-bool]: paired_usage gives one row per agent and model on each side, so the lengths match
    for base, helped in zip(*paired_usage(sessions, row["helper"], repeats), strict=True):
        if (base["agent"], base["model"]) == agent:
            scored = base["passes"] + base["fails"]
            text = f"{base['passes']}/{scored} and {helped['passes']}/{helped['passes'] + helped['fails']} sessions pass"
            unscored = base["planned"] - scored
            return f"{text}, {unscored} of {base['planned']} pairs not scored" if unscored else text
    return None


def _level(rows: list[dict[str, Any]]) -> int:
    complete = 0
    for level, numbers in enumerate(_LEVELS, 1):
        if any(rows[n - 1]["status"] != "PASS" for n in numbers):
            break
        complete = level
    return complete


def _release_flag(rows: list[dict[str, Any]], choice: float | None) -> str:
    release_statuses = {r["status"] for r in rows[:7]}
    if "FAIL" in release_statuses:
        return "RED"
    if release_statuses != {"PASS"}:
        return "OPEN"
    return "GREEN" if meets_choice_threshold(choice) else "YELLOW"


def _badge(level: int, release: str, usage: list[dict[str, Any]], choice: float | None) -> str:
    names = {r["agent"] for r in usage}
    displayed = []
    for row in usage:
        name = _AGENT_NAMES.get(row["agent"], row["agent"])
        if len(names) != len(usage):
            name += f" ({row['model']})"
        score = row.get("pilot_usage", row["usage"])
        displayed.append(f"{name} {_format(score, 'INCONCLUSIVE')}")
    return f"AI-Ready Level {level} · Release {release} · Usage: {', '.join(displayed) or 'NOT RUN'} · Choice {_format(choice, 'NOT RUN')}"


def _format(value: float | None, missing: str) -> str:
    return f"{value:.1f}" if value is not None else missing


def _record_url(record: str, directory: Path | None = None) -> str:
    path = Path(record)
    if directory is not None and path.is_absolute() and path.is_relative_to(directory.parent):
        return quote(Path(relpath(path, directory)).as_posix(), errors="replace")
    windows = PureWindowsPath(record)
    if windows.is_absolute():
        target = windows.as_posix()
        if target[:8].lower() == "//?/unc/":
            target = "//" + target[8:]
        elif windows.drive.endswith(":"):
            target = target.removeprefix("//?/")
        prefix = "file:" if target.startswith("//") else "file:///"
        return prefix + quote(target, safe="/:", errors="replace")
    prefix = "file://" if record.startswith("/") else ""
    return prefix + quote(record, errors="replace")


def markdown(card: dict[str, Any], *, directory: Path | None = None) -> str:
    from dokimi import markdown_cell  # local: the import block is under change in open PR #2014; whoever merges second moves this to it

    component = f" · {card['component']}" if card.get("component") else ""
    lines = [f"# {card['product']}{component}", "", f"**{card['badge']}**", "", card["profile"], "",
             "| Action | Measured | Status | Record |", "|---|---|---|---|"]
    for row in card["actions"]:
        links = [f"[Evidence]({_record_url(row['record'], directory)})"] if row["record"] else []
        links.extend(f"[Previous evidence]({_record_url(record, directory)})" for record in row.get("related_records", []))
        link = _action_links(card, row, ", ".join(links) or "—", directory)
        measured = markdown_cell.cell(row["measurement"])
        lines.append(f"| {row['action']}. {row['name']} | {measured} | {row['status']} | {link} |")
    lines += ["", "## Fixes", ""]
    lines.extend(f"- {fix['text']}" for fix in card["fixes"])
    if card["notes"]:
        lines += ["", "## Evidence notes", "", *[f"- {note}" for note in card["notes"]]]
    return "\n".join(lines) + "\n"


def _action_links(card: dict, row: dict, evidence: str, directory: Path | None) -> str:
    record = card.get("findings_record")
    if not record or not row.get("findings"):
        return evidence
    uri = _record_url(record.removesuffix(".json") + ".md", directory)
    return " · ".join([evidence, *(f"[{identifier}]({uri}#{identifier})" for identifier in row["findings"])])
