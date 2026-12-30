# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Turn visibility records into the upper-tier checklist actions."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any
from urllib.parse import SplitResult, urlsplit

from .web import public_url

_VENDORS = {"Intel": ("intel.com", "intel.github.io"), "AMD": ("amd.com",), "Arm": ("arm.com",), "NVIDIA": ("nvidia.com",)}


def _choice_score(row: dict[str, Any]) -> float | None:
    value = row.get("choice")
    if row.get("status") != "COMPLETE" or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value <= 10 else None


def meets_choice_threshold(value: float | None) -> bool:
    return value is not None and 8.5 <= value <= 10


def visibility_actions(data: dict[str, Any], component: str | None, past: list[dict[str, Any]]) -> dict[str, Any]:
    scores = data.get("components", {}).get(component, {}) if component else data.get("scores", {})
    training = _choice_score(scores.get("training", {}))
    web = scores.get("web", {})
    choice = _choice_score(web)
    outcome: dict[str, Any] = {"training": training, "web": choice, "actions": [], "previous_index": None}
    if web.get("status") != "COMPLETE":
        if web.get("status") == "INCONCLUSIVE":
            outcome["actions"].append((8, "OPEN", "Web scan evidence is incomplete"))
        elif (row := scores.get("training", {})).get("status", "NOT RUN") != "NOT RUN":
            outcome["actions"].append((8, "NOT RUN", _training_only(row, training)))
        return outcome
    answers = [r for r in data.get("answers", []) if r["mode"] == "web" and (not component or r.get("component") == component)]
    complete = [r for r in answers if r["status"] == "COMPLETE"]
    questions = {r["question"] for r in answers}
    previous = _previous_choice(data, past, component)
    if previous is not None:
        outcome["previous_index"] = previous[0]
    outcome["actions"] = [(8, "PASS", f"{web['answers']}/{web['planned']} web answers"),
                          _pages(data, complete), _coverage(data, questions), _plans(data, complete),
                          _authority(data, choice, complete, previous[1] if previous is not None else None)]
    return outcome


def _training_only(row: dict[str, Any], choice: float | None) -> str:
    score = f"Choice {choice:.1f}" if choice is not None else "no Choice value"
    answers, planned = row.get("answers"), row.get("planned")  # a component entry is not held to the score schema
    counts = f", {answers}/{planned} answers" if isinstance(answers, int) and isinstance(planned, int) else ""
    return f"Web scan not run; training-only scan: {score}{counts}"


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
               previous: float | None) -> tuple[int, str, str]:
    sources = data.get("owner_sources")
    owners = ([urlsplit(clean) for url in sources if (clean := public_url(url)) and clean == url]
              if isinstance(sources, list) else [])
    if not owners:
        return 12, "OPEN", "Product owner citation sources unavailable"
    owner_count, other_counts = _citation_counts(rows, owners)
    vendors = {label: sum(n for host, n in other_counts.items() if any(_in_domain(host, d) for d in domains))
               for label, domains in _VENDORS.items()}
    rank = 1 + sum(count > owner_count for count in vendors.values())
    other = ", ".join(f"{label} {count}" for label, count in vendors.items())
    measurement = f"Product owner {owner_count}; other vendor citations: {other}"
    if previous is None or choice is None or not (owner_count or other_counts):
        return 12, "OPEN", f"{measurement}; consecutive-quarter Choice or citation evidence unavailable"
    passes = meets_choice_threshold(previous) and meets_choice_threshold(choice) and owner_count and rank <= 3
    status = "PASS" if passes else "FAIL"
    return 12, status, f"{measurement}; consecutive-quarter Choice {previous:.1f}, {choice:.1f}"


def _citation_counts(rows: list[dict[str, Any]], owners: list[SplitResult]) -> tuple[int, Counter[str]]:
    owner_count = 0
    others: Counter[str] = Counter()
    for row in rows:
        for raw in row.get("citations") or []:
            if url := public_url(raw):
                citation = urlsplit(url)
                if any(_matches_source(citation, source) for source in owners):
                    owner_count += 1
                elif host := citation.hostname:
                    others[host] += 1
    return owner_count, others


def _in_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _matches_source(citation: SplitResult, source: SplitResult) -> bool:
    host, domain = citation.hostname, source.hostname
    if not host or not domain or not _in_domain(host, domain):
        return False
    if source.port is not None and citation.port != source.port:
        return False
    path = source.path.rstrip("/")
    return not path or citation.path == path or citation.path.startswith(path + "/")


def _previous_choice(data: dict[str, Any], past: list[dict[str, Any]],
                     component: str | None) -> tuple[int, float] | None:
    expected = _quarter(data["observed_at"]) - 1
    for index, record in sorted(enumerate(past), key=lambda pair: pair[1]["observed_at"], reverse=True):
        if record.get("product") != data["product"] or _quarter(record["observed_at"]) != expected:
            continue
        scores = record.get("components", {}).get(component, {}) if component else record.get("scores", {})
        web = scores.get("web", {})
        if web.get("status") == "COMPLETE":
            choice = _choice_score(web)
            return (index, choice) if choice is not None else None
    return None


def _quarter(value: str) -> int:
    day = date.fromisoformat(value[:10])
    return day.year * 4 + (day.month - 1) // 3
