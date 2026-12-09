# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Turn visibility records into the upper-tier checklist actions."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any
from urllib.parse import urlsplit

_VENDORS = {"Intel": ("intel.com", "intel.github.io"), "AMD": ("amd.com",), "Arm": ("arm.com",), "NVIDIA": ("nvidia.com",)}


def _choice_score(row: dict[str, Any]) -> float | None:
    value = row.get("choice")
    return value if type(value) in (int, float) and 0 <= value <= 10 else None


def visibility_actions(data: dict[str, Any], component: str | None, past: list[dict[str, Any]]) -> dict[str, Any]:
    scores = data.get("components", {}).get(component, {}) if component else data.get("scores", {})
    training = _choice_score(scores.get("training", {}))
    web = scores.get("web", {})
    choice = _choice_score(web)
    outcome = {"training": training, "web": choice, "actions": []}
    if web.get("status") != "COMPLETE":
        if web.get("status") == "INCONCLUSIVE":
            outcome["actions"].append((8, "OPEN", "Web scan evidence is incomplete"))
        return outcome
    answers = [r for r in data.get("answers", []) if r["mode"] == "web" and (not component or r.get("component") == component)]
    complete = [r for r in answers if r["status"] == "COMPLETE"]
    questions = {r["question"] for r in answers}
    outcome["actions"] = [(8, "PASS", f"{web['answers']}/{web['planned']} web answers"),
                          _pages(data, complete), _coverage(data, questions), _plans(data, complete),
                          _authority(data, choice, complete, past, component)]
    return outcome


def _pages(data: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[int, str, str]:
    wrong_ids = {r["id"] for r in rows if not all(r["checks"].values())}
    wrong = [r for r in data.get("wrong_pages", []) if wrong_ids.intersection(r["answers"])]
    unresolved = [r for r in wrong if not r.get("fix") or not r["fix"].get("record") or r["fix"].get("status") != "PASS"]
    freshness = data.get("freshness", {})
    measured = all(freshness.get(name, {}).get("status") == "COMPLETE" for name in ("Context7", "DeepWiki"))
    status = "PASS" if not unresolved and measured else "OPEN"
    return 9, status, f"{len(wrong) - len(unresolved)}/{len(wrong)} cited pages with verification, index freshness {'recorded' if measured else 'incomplete'}"


def _coverage(data: dict[str, Any], questions: set[str]) -> tuple[int, str, str]:
    coverage = data.get("coverage_pages", {})
    found = {q for q in questions if any(row["pass"] for row in coverage.get(q, []))}
    status = "PASS" if found == questions and questions else "OPEN" if any(q not in coverage for q in questions) else "FAIL"
    return 10, status, f"Current page present and cited for {len(found)}/{len(questions)} questions"


def _plans(data: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[int, str, str]:
    lost = {r["question"] for r in rows if not r["checks"]["rank"]}
    plans = data.get("content_plans")
    verified = {
        q for q, plan in (plans.items() if isinstance(plans, dict) else ())
        if q in lost and isinstance(plan, dict) and all(plan.get(k) for k in ("owner", "date", "record", "verified_after"))
    }
    return 11, "PASS" if lost == verified else "OPEN", f"{len(verified)}/{len(lost)} lost questions with re-scanned content plans"


def _authority(data: dict[str, Any], choice: float | None, rows: list[dict[str, Any]],
               past: list[dict[str, Any]], component: str | None) -> tuple[int, str, str]:
    counts = Counter(host for r in rows for url in r.get("citations", []) if (host := urlsplit(url).hostname))
    vendors = {label: sum(n for host, n in counts.items() if any(host == d or host.endswith("." + d) for d in domains))
               for label, domains in _VENDORS.items()}
    intel_rank = 1 + sum(count > vendors["Intel"] for count in vendors.values())
    previous = _previous_choice(data, past, component)
    measurement = ", ".join(f"{k} {v}" for k, v in vendors.items())
    if previous is None or choice is None or not counts:
        return 12, "OPEN", f"{measurement}; consecutive-quarter Choice or citation evidence unavailable"
    if min(previous, choice) >= 8.5 and vendors["Intel"] and intel_rank <= 3:
        return 12, "PASS", f"{measurement}; consecutive-quarter Choice {previous:.1f}, {choice:.1f}"
    return 12, "FAIL", f"{measurement}; consecutive-quarter Choice {previous:.1f}, {choice:.1f}"


def _previous_choice(data: dict[str, Any], past: list[dict[str, Any]], component: str | None) -> float | None:
    expected = _quarter(data["observed_at"]) - 1
    for record in sorted(past, key=lambda r: r["observed_at"], reverse=True):
        if record.get("product") != data["product"] or _quarter(record["observed_at"]) != expected:
            continue
        scores = record.get("components", {}).get(component, {}) if component else record.get("scores", {})
        web = scores.get("web", {})
        if web.get("status") == "COMPLETE":
            return _choice_score(web)
    return None


def _quarter(value: str) -> int:
    day = date.fromisoformat(value[:10])
    return day.year * 4 + (day.month - 1) // 3
