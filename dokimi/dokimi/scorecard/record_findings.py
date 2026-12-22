# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extract and verify findings against recorded AI-Ready check results."""

from __future__ import annotations

import json
import stat
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from dokimi.agent_run.scoring import has_repeat_identity
from dokimi.files import InputError

from .choice import WEIGHTS
from .findings import CLOSED, UNSCORED, _session_key, agent_cells, check_agent_profile
from .web import public_url

if TYPE_CHECKING:
    from dokimi.spend import Spend

    from .choice import Scan

_CHOICE_CHECKS = {
    "recall": (8, "The answer did not mention the product", "Make the product discoverable for this question."),
    "rank": (8, "The product was not the first recommendation", "Explain when the product is the best fit."),
    "current": (8, "The answer missed the current installation or API path", "Publish the current path with a runnable example."),
    "no_retired": (8, "The answer recommended a retired path without a caveat", "Mark the retired path and link to its replacement."),
    "citation": (9, "A wrong answer cited this page", "Check the cited page and verify the correction with a new scan."),
    "coverage": (10, "The current page was not retrieved in the top ten and cited", "Improve the visibility of the current page."),
    "plan": (11, "A lost recommendation has no verified content plan", "Assign a content plan and verify it with a new scan."),
}


def with_recorded_findings(observations: dict, kind: str, data: dict, record: Path,
                           previous: dict | None) -> dict:
    _check_context(observations, kind, data)
    findings = {row["signature"]: row for row in _extract(observations, kind, data, record)}
    pending_for_authored: dict[str, dict] = {}
    for row in (previous or {}).get("findings", []):
        selector = row.get("selector")
        if not selector or selector["kind"] != kind:
            continue
        signature = row["signature"]
        if signature in findings:
            latest = findings[signature]
            latest["status"] = "open"
            if kind != "release_check" and row["status"] not in CLOSED:
                seen = _matching_cells(row, observations, data)
                pending = {cell for cell in _retest_cells(row) if seen.get(cell) is not True}
                latest["retest_cells"] = sorted(pending.union(latest["scope"]["sessions"]))
            fields = ("owner", "fix", "done_when", "repro", "retest")
            latest.update({field: row[field] for field in fields})
        elif row["status"] not in CLOSED and recorded_verdict(row, observations, data) == "PASS":
            findings[signature] = {
                **row, "status": "verified",
                "scope": {**row["scope"], "affected": 0, "sessions": []},
                "evidence": _evidence(data, record),
            }
            if kind != "release_check":
                findings[signature]["retest_cells"] = sorted(_retest_cells(row))
        elif row["status"] in CLOSED and recorded_verdict(row, observations, data) == "PASS":
            findings[signature] = {**row, "evidence": _evidence(data, record)}
        elif kind != "release_check" and row["status"] not in CLOSED:
            pending_for_authored[signature] = row
    authored = [_attach_recorded_selector(row, findings.get(row["signature"]), pending_for_authored.get(row["signature"]))
                for row in observations["findings"]]
    overrides = {row["signature"] for row in authored}
    return {**observations, "findings": [*authored, *(row for key, row in findings.items() if key not in overrides)]}


def _attach_recorded_selector(row: dict, recorded: dict | None, pending: dict | None) -> dict:
    if recorded is not None and recorded["status"] in CLOSED:
        return row
    closed = row["status"] in CLOSED
    if closed and recorded is not None and recorded["type"] not in UNSCORED:
        raise InputError("cannot close a finding with a matching recorded failure")
    evidence = recorded or (None if closed else pending)
    if evidence is None:
        return row
    result = {**row, "selector": evidence["selector"]}
    if pending is not None or "retest_cells" in evidence:
        result["retest_cells"] = sorted(_retest_cells(row) | _retest_cells(evidence))
    return result


def _extract(context: dict, kind: str, data: dict, record: Path) -> list[dict]:
    evidence = _evidence(data, record)
    if kind == "release_check":
        return [_release_finding(context, item, evidence) for item in data["items"]
                if item["status"] != "PASS" and item.get("reason") != "no items declared"]
    if kind == "agent_run":
        return _agent_findings(context, data, evidence, record)
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in data["answers"]:
        if not context.get("component") or row.get("component") == context["component"]:
            groups[row["question"], row["mode"]].append(row)
    return [item for (question, mode), rows in groups.items()
            for item in _choice_findings(context, data, question, mode, rows, evidence)]


def _evidence(data: dict, record: Path) -> dict:
    observed = data.get("observed_at") or data.get("generated_at")
    checked = (datetime.fromisoformat(observed).date() if observed else
               datetime.fromtimestamp(record.stat().st_mtime, timezone.utc).date())
    return {"checker": str(record), "checked": checked.isoformat(), "transcripts": []}


def _check_context(context: dict, kind: str, data: dict) -> None:
    if kind == "agent_run":
        check_agent_profile(context, data)
        return
    if data["product"] != context["product"]:
        raise InputError("findings product does not match the evidence")
    if kind == "release_check" and data["profile"] != context["profile"]:
        raise InputError("findings profile does not match the release evidence")


def _finding(context: dict, selector: dict, action: int, finding_type: str, severity: str,
             symptom: str, cause: str, location: str, fix: str, evidence: dict, scope: dict) -> dict:
    signature = json.dumps([context.get(k) for k in ("product", "profile", "component")] + [selector],
                           sort_keys=True, separators=(",", ":"))
    badge = ("Holds Level 1 and the release gate." if severity == "blocker" else
             "Excluded from scoring." if finding_type in {"environment", "harness"} else
             "Does not change the action or the badge." if selector.get("warning") else
             "Feeds the visibility evidence for this action.")
    return {
        "signature": signature, "action": action, "type": finding_type, "severity": severity, "selector": selector,
        "symptom": symptom, "location": location, "cause": cause, "scope": {**scope, "profiles": [context["profile"]]},
        "evidence": evidence, "fix": fix, "done_when": "The selected check passes in a new run.",
        "owner": {"environment": "lab", "harness": "Dokimi"}.get(finding_type, "unassigned"),
        "status": "new", "badge_effect": badge, "repro": None, "retest": None,
    }


def _release_finding(context: dict, item: dict, evidence: dict) -> dict:
    action, name = item["action"], item["item"]
    blocked = item["status"] == "FAIL"
    warning = item.get("source_verdict") == "WARN"
    if blocked:
        finding_type = "code/package" if action <= 2 else "docs/listing"
        fix = "Correct the delivery item against the release specification and verify it on a clean profile."
    elif warning:
        finding_type = "code/package" if action <= 2 else "docs/listing"
        fix = "Review the original Sandbox warning and rerun the scan."
    else:
        finding_type = "environment"
        fix = "Restore the required check environment and collect a new result."
    selector = {"kind": "release_check", "action": action, "item": name, "inconclusive": not blocked and not warning}
    if warning:
        selector["warning"] = True
    location = item.get("location") or name
    if item.get("http_status"):
        location += f" · HTTP {item['http_status']}"
    return _finding(context, selector, action, finding_type, "blocker" if blocked else "minor" if warning else "major",
                    f"{name} · {item.get('source_verdict', item['status'])}", item.get("reason") or "The checker recorded no diagnostic.",
                    location, fix, evidence, {"sessions": [name], "agents": [], "total": 1})


def _agent_findings(context: dict, data: dict, evidence: dict, record: Path) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in agent_cells(context, data).values():
        groups[row["task"], row["arm"]].append(row)
    findings = []
    # Prefer an investigator's attributed cause for the sessions it already covers.
    authored = {cell for row in context["findings"] if row.get("agent_evidence")
                for cell in row["scope"]["sessions"]}
    for (task, arm), rows in groups.items():
        failures: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            if row["verdict"] != "PASS" and _session_key(row) not in authored:
                failures[_agent_error(row)].append(row)
        for check, affected in failures.items():
            selector = {"kind": "agent_run", "task": task, "arm": arm, "check": check}
            infrastructure = check.startswith("inconclusive")
            cause = affected[0].get("reason") if infrastructure else None
            finding_type = "agent behaviour"
            if infrastructure:
                finding_type = "environment" if any(word in (cause or "").casefold() for word in
                                                     ("gpu", "proxy", "docker executable", "unavailable environment")) else "harness"
            sample = affected[0]
            traces = list(dict.fromkeys(str(record.parent / row["transcript"])
                                        for row in affected if row.get("transcript")))[:3]
            fix = ("Restore the required checker or runner and repeat the task." if infrastructure else
                   "Trace the failed checker outcome and correct the guidance or product behavior behind it.")
            finding = _finding(
                context, selector, 6, finding_type, "major",
                f"{task} · {'inconclusive agent session' if infrastructure else check}",
                cause or "The independent checker recorded this outcome.",
                f"{task} · {arm}", fix, {**evidence, "transcripts": traces},
                {"sessions": [_session_key(row) for row in affected], "total": len(rows),
                 "agents": sorted({row["agent"] for row in affected})},
            )
            step = _last_read(sample, record.parent)
            if step:
                finding["agent_step"] = f"Last file read in the available trace {step}."
            findings.append(finding)
    return findings


def _agent_error(row: dict) -> str:
    if row["verdict"] == "INCONCLUSIVE":
        return f"inconclusive · {row['reason']}" if row.get("reason") else "inconclusive"
    if row["false_success"]:
        return "claimed success but the checker failed"
    failed = [label for key, label in (("correct", "correctness"), ("integrity", "integrity"),
                                       ("no_hallucination", "no-hallucination check")) if row.get(key) is False]
    return " and ".join(failed) + " failed" if failed else "checker failed"


def _last_read(row: dict, root: Path) -> str | None:
    from dokimi.repos.events import convert

    fmt = {"claude-code": "claude-stream-json", "codex": "codex-json"}.get(row["agent"])
    if not fmt or not row.get("transcript"):
        return None
    try:
        trace = (root / row["transcript"]).resolve()
        if not trace.is_relative_to(root) or trace.suffix != ".jsonl":
            return None
        info = trace.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024 * 1024:
            return None
        events = convert(fmt, trace.read_text(encoding="utf-8")).events
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError):
        return None
    return next((event["path"] for event in reversed(events)
                 if event.get("kind") == "read" and event.get("path") and not event.get("denied")), None)


def _choice_findings(context: dict, data: dict, question: str, mode: str, rows: list[dict],
                     evidence: dict) -> list[dict]:
    complete = [row for row in rows if row["status"] == "COMPLETE"]
    selectors = [dict(kind="choice_scan", question=question, mode=mode, check=check)
                 for check in _CHOICE_CHECKS if check != "citation"]
    pages = {url for row in complete for url in _citations(row) if not all(row.get("checks", {}).values())}
    selectors.extend(dict(kind="choice_scan", question=question, mode=mode, check="citation", page=page)
                     for page in sorted(pages))
    findings = []
    for selector in selectors:
        affected = [row for row in complete if _choice_verdict(selector, data, row) is False]
        if not affected:
            continue
        action, symptom, fix = _CHOICE_CHECKS[selector["check"]]
        sample = affected[0]
        scope = _choice_scope(rows, affected)
        location = selector.get("page") or f"{question} · {mode}"
        finding = _finding(context, selector, action, "docs/listing" if action == 9 else "AI answer", "major",
                           f"{question} · {symptom}", symptom + " according to the recorded check.",
                           location, fix, evidence, scope)
        if sample.get("answer") and sample.get("model"):
            finding["answer"] = {
                "question": question, "phrasing": sample.get("prompt") or str(sample.get("phrasing", "unavailable")),
                "model": sample["model"], "text": sample["answer"], "citations": _citations(sample),
                "competitors": sorted(set(sample.get("competitors", []))),
                "intel_page": public_url(sample.get("page")) or "No current page was supplied in the answer key.",
            }
        findings.append(finding)
    errors = [row for row in rows if row["status"] == "INCONCLUSIVE"]
    if errors:
        selector = dict(kind="choice_scan", question=question, mode=mode, check="inconclusive")
        findings.append(_finding(context, selector, 8, "harness", "major", f"{question} · Choice check inconclusive",
                                 errors[0].get("reason") or "The model route or judge did not supply a usable result.",
                                 f"{question} · {mode}", "Restore the model route or judge and rerun the check.",
                                 evidence, _choice_scope(rows, errors)))
    return findings


def _choice_scope(planned: list[dict], affected: list[dict]) -> dict:
    return {"sessions": sorted({_cell(row) for row in affected}), "total": len({_cell(row) for row in planned}),
            "agents": sorted({row["model"] for row in affected if row.get("model")})}


def _cell(row: dict) -> str:
    fields = (row.get("model"), row.get("phrasing"), row.get("repeat"))
    return json.dumps(fields if all(field is not None for field in fields) else (row["id"],), separators=(",", ":"))


def _citations(row: dict) -> list[str]:
    return sorted({url for value in row.get("citations", []) if (url := public_url(value))})


def _choice_verdict(selector: dict, data: dict, row: dict) -> bool | None:
    check = selector["check"]
    if row["status"] != "COMPLETE":
        return None
    checks = row.get("checks", {})
    if check == "inconclusive":
        return True
    if check in {"recall", "rank", "current", "no_retired"}:
        return None if row.get("migration") else checks.get(check)
    if row["mode"] != "web":
        return None
    if check == "citation":
        return _citation_verdict(selector["page"], data, row)
    if check == "coverage":
        return next((item["pass"] for item in data.get("coverage_pages", {}).get(row["question"], [])
                     if item["id"] == row["id"]), None)
    if check != "plan" or checks.get("rank") is None:
        return None
    plan = data.get("content_plans", {}).get(row["question"], {})
    return checks["rank"] or all(plan.get(field) for field in ("owner", "date", "record", "verified_after"))


def _citation_verdict(page: str, data: dict, row: dict) -> bool | None:
    checks = row.get("checks")
    if not isinstance(checks, dict) or not checks:
        return None
    if checks.keys() == WEIGHTS.keys() and all(value is True for value in checks.values()):
        return True
    if page not in _citations(row):
        return None
    return any(r.get("url") == page and r["fix"].get("status") == "PASS" and r["fix"].get("record")
               for r in data.get("wrong_pages", []) if isinstance(r.get("fix"), dict))


def _recorded_release_verdict(finding: dict, items: list[dict]) -> str:
    selector = finding["selector"]
    action, name = selector["action"], selector["item"]
    matches = [row for row in items if row["action"] == action and row["item"] == name]
    legacy_warning = finding.get("severity") == "minor" and finding.get("symptom") == f"{name} · WARN"
    warning = selector.get("warning") is True or legacy_warning
    if warning and any(row.get("source_verdict") == "WARN" for row in matches):
        return "FAIL"
    statuses = {row["status"] for row in matches if row.get("source_verdict") != "WARN"}
    if warning and "FAIL" in statuses:
        statuses.remove("FAIL")
        if not statuses:
            return "PASS"  # The same check can still have a separate blocker.
    if selector["inconclusive"] and statuses == {"FAIL"}:
        return "PASS"  # The harness can now report a separate, scored product failure.
    if "FAIL" in statuses:
        return "FAIL"
    return "PASS" if statuses == {"PASS"} else "INCONCLUSIVE"


def recorded_verdict(finding: dict, context: dict, data: dict) -> str:
    selector = finding["selector"]
    kind = selector["kind"]
    _check_context(context, kind, data)
    if kind == "release_check":
        return _recorded_release_verdict(finding, data["items"])
    observed = _matching_cells(finding, context, data)
    matched = [observed.get(cell) for cell in _retest_cells(finding)]
    if False in matched:
        return "FAIL"
    return "PASS" if matched and all(value is True for value in matched) else "INCONCLUSIVE"


def verify_release_item(finding: dict, context: dict, spec: dict, base: Path) -> str:
    from .release import check_items

    selector = finding.get("selector", {})
    if selector.get("kind") != "release_check":
        raise InputError("--release-spec requires a release check finding")
    _check_context(context, "release_check", spec)
    items = check_items(spec, base, selector["action"], selector["item"])
    return recorded_verdict(finding, context, {**spec, "items": items})


def verify_choice_cells(finding: dict, context: dict, scan: Scan) -> tuple[str, Spend]:
    from .choice import model_route

    selector = finding.get("selector", {})
    if selector.get("kind") != "choice_scan":
        raise InputError("--answer-key requires a Choice finding")
    _check_context(context, "choice_scan", scan.key)
    cells = []
    for cell in sorted(_retest_cells(finding)):
        try:
            value = json.loads(cell)
        except (ValueError, RecursionError) as exc:
            raise InputError("invalid Choice cell identifier") from exc
        match value:
            case [str(model), int(phrasing), int(repeat)] if all(model.partition("/")[::2]) and min(phrasing, repeat) > 0:
                cells.append((model, phrasing, repeat))
            case _:
                raise InputError("a live recheck requires model, phrasing and repeat in the original scan")
    if not cells:
        raise InputError("the finding has no recorded Choice cells to rerun")
    if model_route(*scan.judge) in {model_route(*model.split("/", 1)) for model, _, _ in cells}:
        raise InputError("use a different provider/model for the Choice judge")
    data, spend = scan.run_cells(selector["question"], selector["mode"], cells, context.get("component"))
    return recorded_verdict(finding, context, data), spend


def agent_retest_cells(finding: dict) -> tuple[str, str, list[tuple[str, str, int]]]:
    selector = finding.get("selector", {})
    if selector.get("kind") != "agent_run":
        raise InputError("--tasks requires an agent session finding")
    task, arm = selector["task"], selector["arm"]
    cells = []
    for cell in sorted(_retest_cells(finding)):
        try:
            name, agent, model, helper, repeat = (unquote(part, errors="surrogatepass") for part in cell.split("/"))
            index = int(repeat)
        except ValueError as exc:
            raise InputError("invalid agent session identifier") from exc
        key = _session_key({"task": task, "agent": agent, "model": model, "arm": arm, "repeat": index})
        if not agent or not model or name != task or helper != arm or index < 1 or cell != key:
            raise InputError("agent session identifier must match the recorded task and arm")
        cells.append((agent, model, index))
    if not cells:
        raise InputError("the finding has no recorded agent sessions to rerun")
    return task, arm, cells


def _retest_cells(finding: dict) -> set[str]:
    return set(finding.get("retest_cells", finding["scope"]["sessions"]))


def _matching_cells(finding: dict, context: dict, data: dict) -> dict[str, bool | None]:
    selector = finding["selector"]
    observed: dict[str, bool | None] = {}
    if selector["kind"] == "agent_run":
        return {key: _agent_verdict(row, selector) for key, row in agent_cells(context, data).items()
                if row["task"] == selector["task"] and row["arm"] == selector["arm"]}
    for row in data["answers"]:
        if row["question"] != selector["question"] or row["mode"] != selector["mode"]:
            continue
        if context.get("component") and row.get("component") != context["component"]:
            continue
        cell = _cell(row)
        if cell in observed:
            raise InputError("Choice evidence contains a duplicate model, phrasing and repeat")
        observed[cell] = _choice_verdict(selector, data, row)
    return observed


def _agent_verdict(row: dict, selector: dict) -> bool | None:
    if not has_repeat_identity(row):
        return None
    if selector["check"].startswith("inconclusive"):
        return row["verdict"] != "INCONCLUSIVE"
    if row["verdict"] == "PASS":
        return True
    if row["verdict"] == "FAIL" and _agent_error(row) == selector["check"]:
        return False
    return None
