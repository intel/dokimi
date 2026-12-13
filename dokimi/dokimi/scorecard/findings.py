# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Group observed AI-Ready findings and compare them to a previous report."""

from __future__ import annotations

import re
from collections import defaultdict
from hashlib import sha256
from os.path import relpath
from pathlib import Path, PurePosixPath, PureWindowsPath
from shlex import join
from typing import Any
from urllib.parse import quote

from dokimi.agent_run.scoring import has_repeat_identity
from dokimi.files import InputError

ACTION_LEVELS = (1, 1, 1, 1, 2, 2, 3, 4, 4, 5, 5, 6)
UNSCORED = {"harness", "environment"}
CLOSED = {"fixed", "verified"}
SEVERITY = {"blocker": 0, "major": 1, "minor": 2}
CONTEXT = ("product", "profile", "component")


def same_context(a: dict, b: dict) -> bool:
    return all(a.get(key) == b.get(key) for key in CONTEXT)


def finding_id(signature: str) -> str:
    return "F-" + sha256(signature.encode("utf-8", errors="surrogatepass")).hexdigest()[:12].upper()


def compile_findings(observations: dict, previous: dict | None = None) -> dict:
    if previous and not same_context(observations, previous):
        raise InputError("previous findings must match the product, profile and component")
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in observations["findings"]:
        grouped[row["signature"]].append(row)
    prior = {row["signature"]: row for row in previous["findings"]} if previous else {}
    findings = [_group(signature, rows, prior.get(signature)) for signature, rows in grouped.items()]
    findings.extend({**row, "observed": False} for signature, row in prior.items() if signature not in grouped)
    if len({row["id"] for row in findings}) != len(findings):
        raise InputError("finding signatures produced a duplicate ID")
    findings.sort(key=lambda row: (row["type"] in UNSCORED, SEVERITY[row["severity"]], row["action"], row["id"]))
    return {**{key: observations.get(key) for key in CONTEXT}, "findings": findings}


def check_agent_profile(context: dict, run: dict) -> None:
    if "profile" in run and run["profile"] != context["profile"]:
        raise InputError("findings profile does not match the agent evidence")


def with_agent_evidence(observations: dict, run: dict, record: Path) -> dict:
    check_agent_profile(observations, run)
    sessions = list(agent_cells(observations, run).values())
    findings = [_observe_agent_rows(row, sessions, observations["profile"], record) for row in observations["findings"]]
    return {**observations, "findings": findings}


def agent_cells(context: dict, run: dict) -> dict[str, dict]:
    component = context.get("component")
    cells: dict[str, dict] = {}
    for row in run["sessions"]:
        if component and row.get("component") != component:
            continue
        key = _session_key(row)
        if key in cells:
            raise InputError("agent evidence contains a duplicate task, agent, model, arm and repeat")
        cells[key] = row
    return cells


def _observe_agent_rows(row: dict, sessions: list[dict], profile: str, record: Path) -> dict:
    selector = row.get("agent_evidence")
    if selector is None:
        return row
    tasks, verdict = selector["tasks"], selector["verdict"]
    if not isinstance(tasks, list) or not tasks or not all(isinstance(task, str) and task for task in tasks):
        raise InputError("a finding's agent evidence needs at least one task name")
    if verdict not in {"PASS", "FAIL", "INCONCLUSIVE"}:
        raise InputError("a finding's agent evidence needs a checker verdict")
    if verdict == "INCONCLUSIVE" and row["type"] not in UNSCORED:
        raise InputError("inconclusive agent evidence belongs to harness or environment findings")
    planned = [session for session in sessions if session["task"] in tasks]
    closed = row["status"] in CLOSED
    if closed and any(not has_repeat_identity(session) for session in planned):
        raise InputError("closing an agent finding requires unambiguous repeat evidence")
    matched = [session for session in planned if session["verdict"] == verdict and
               ("reason" not in selector or session.get("reason") == selector["reason"])]
    if not matched:
        raise InputError("no agent sessions match the finding's evidence selector")
    if closed and set(tasks) != {session["task"] for session in planned}:
        raise InputError("closing an agent finding requires evidence for every selected task")
    if (verdict == "PASS") != closed or (closed and len(matched) != len(planned)):
        raise InputError("closing an agent finding requires passing evidence for every selected session")
    scope = {"sessions": [] if closed else [_session_key(session) for session in matched], "total": len(planned),
             "profiles": [profile], "agents": sorted({session["agent"] for session in matched})}
    traces = [str(record.parent / session["transcript"]) for session in matched if session.get("transcript")]
    evidence = {**row["evidence"], "checker": str(record), "transcripts": list(dict.fromkeys(traces))[:3]}
    return {**row, "scope": scope, "evidence": evidence}


def _session_key(session: dict) -> str:
    return "/".join(quote(str(session[key]), safe="", errors="surrogatepass")
                    for key in ("task", "agent", "model", "arm", "repeat"))


def _merged_scope(rows: list[dict]) -> dict:
    totals = {row["scope"]["total"] for row in rows}
    if len(totals) != 1:
        raise InputError("observations with one signature must use the same planned session total")
    scopes = {key: sorted({entry for row in rows for entry in row["scope"][key]})
              for key in ("sessions", "profiles", "agents")}
    aggregate = [row["scope"].get("affected", 0) for row in rows if not row["scope"]["sessions"]]
    if any(aggregate) and (len(rows) > 1 or scopes["sessions"]):
        raise InputError("an aggregate finding cannot be combined without session identifiers")
    affected, total = len(scopes["sessions"]) or sum(aggregate), totals.pop()
    if affected < 0 or affected > total:
        raise InputError("affected sessions exceed the planned session total")
    return {**scopes, "affected": affected, "total": total}


def _trend(status: str, prior: dict | None) -> str:
    if status in CLOSED:
        return "fixed"
    if status == "regressed" or (prior and prior["status"] in CLOSED):
        return "regressed"
    return "repeated" if prior else "new"


def _group(signature: str, rows: list[dict], prior: dict | None) -> dict:
    latest = max(rows, key=lambda row: row["evidence"]["checked"])
    if any((row["action"], row["type"]) != (latest["action"], latest["type"]) for row in rows):
        raise InputError("one finding signature must identify one action and finding type")
    if len({row["status"] in CLOSED for row in rows}) > 1:
        raise InputError(f"finding signature {signature!r} has both open and closed observations")
    row = {**latest}
    row["id"] = finding_id(signature)
    row["level"] = ACTION_LEVELS[row["action"] - 1]
    row["trend"] = _trend(row["status"], prior)
    if row["trend"] == "regressed":
        row["status"] = "regressed"
    row["scope"] = _merged_scope(rows)
    row["observed"] = True
    traces = list(dict.fromkeys(path for item in [latest, *rows] for path in item["evidence"]["transcripts"]))
    row["evidence"] = {**row["evidence"], "transcripts": traces[:3]}
    return row


def blocks_release_action(row: dict) -> bool:
    return row["type"] not in UNSCORED and row["severity"] == "blocker" and row["status"] not in CLOSED


def markdown(report: dict, *, directory: Path | None = None) -> str:
    lines = [f"# Findings for {report['product']}", "", report["profile"], ""]
    for heading, unscored in (("Product findings", False), ("Harness and environment", True)):
        lines += [f"## {heading}", ""]
        rows = [row for row in report["findings"] if (row["type"] in UNSCORED) == unscored]
        if not rows:
            lines += ["No findings recorded.", ""]
        for row in rows:
            lines.extend(_finding_markdown(row, directory))
    return "\n".join(lines).rstrip() + "\n"


def _web_href(url: str) -> str:
    escaped = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", url)
    return quote(escaped, safe=":/?#[]@!$&'*+,;=%", errors="replace")


def _local_path(filename: str, directory: Path | None) -> str:
    path = Path(filename)
    if directory is not None and path.is_absolute():
        try:
            return Path(relpath(path, directory)).as_posix()
        except ValueError:  # Windows paths on different drives cannot be made relative.
            return path.as_posix()
    return filename


def _evidence_href(target: str, directory: Path | None) -> str:
    if target.lower().startswith(("http://", "https://")):
        return _web_href(target)
    filename, marker, fragment = target.partition("#")
    return quote(_local_path(filename, directory) + marker + fragment, safe="/:._-#", errors="replace")


def _evidence_text(index: int, target: str, directory: Path | None, issue: bool) -> str:
    if not issue or target.lower().startswith(("http://", "https://")):
        return f"[Evidence {index}]({_evidence_href(target, directory)})"
    filename, marker, fragment = target.partition("#")
    local = _local_path(filename, directory)
    if PurePosixPath(local).is_absolute() or PureWindowsPath(local).is_absolute():
        local = PureWindowsPath(local).name  # An issue body never names a path on the machine that ran it.
    return f"Evidence {index} `{local}{marker}{fragment}`"


def _finding_markdown(row: dict, directory: Path | None = None, issue: bool = False) -> list[str]:
    identifier = row["id"]
    scope = row["scope"]
    evidence = row["evidence"]
    links = [_evidence_text(index, path, directory, issue)
             for index, path in enumerate([evidence["checker"], *evidence["transcripts"]], 1)]
    unit = "items" if row.get("selector", {}).get("kind") == "release_check" else "sessions"
    count = f"Affected {unit} {scope['affected']}/{scope['total']}." if scope["total"] else "No agent sessions recorded."
    return [
        f'<a id="{identifier}"></a>', f"### {identifier} · {row['symptom']}", "",
        f"Action {row['action']} · Level {row['level']} · {row['severity']} · {row['status']} ({row['trend']})",
        "", f"{row['cause']} Location `{row['location']}`.", "",
        *(["Re-test evidence is pending.", ""] if row.get("observed") is False else []),
        f"{count} "
        f"Profiles {', '.join(scope['profiles']) or 'unavailable'}. Agents {', '.join(scope['agents']) or 'unavailable'}.",
        "", *_context_details(row),
        "", f"Owner {row['owner']}. {row['fix']} {row['done_when']}", "", f"Badge effect. {row['badge_effect']}", "",
        *_retest_instructions(row),
        f"Checked {evidence['checked']}. {' · '.join(links)}", "",
    ]


def _retest_instructions(row: dict) -> list[str]:
    lines = []
    if row["repro"]:
        lines += [f"Reproduce with `{join(row['repro'])}`.", ""]
    if row["retest"]:
        lines += [f"Re-test with `{join(row['retest'])}`.", ""]
    elif selector := row.get("selector"):
        command = f"dokimi recheck {row['id']} --findings findings.json"
        options = {
            "agent_run": "the original task catalog with `--tasks` and a new `--out-dir`",
            "choice_scan": "the answer key with `--answer-key` and a `--judge`",
            "release_check": "the release specification with `--release-spec`",
        }
        lines += [
            f"From the directory containing `findings.json`, preview with `{command} --dry-run --json`.", "",
            f"To re-test, use `{command}` with {options[selector['kind']]}, "
            "or supply a fresh record with `--evidence`.", "",
        ]
    return lines


def _context_details(row: dict) -> list[str]:
    labels = {"agent_step": "Agent step", "current_text": "Current text", "expected_text": "Expected text"}
    lines = [f"{label}. {row[key]}" for key, label in labels.items() if key in row]
    if answer := row.get("answer"):
        lines.extend([
            f"Question. {answer['question']}", f"Phrasing. {answer['phrasing']}",
            f"Model. {answer['model']}", f"Answer. {answer['text']}",
            f"Competitors. {', '.join(answer['competitors']) or 'None recorded'}",
            f"Intel page. {answer['intel_page']}",
            " · ".join(f"[Cited page {index}]({_web_href(url)})"
                       for index, url in enumerate(answer["citations"], 1)),
        ])
    return lines


def issue_drafts(report: dict, *, directory: Path | None = None) -> list[dict[str, Any]]:
    return [
        {"id": row["id"], "title": row["symptom"], "body": "\n".join(_finding_markdown(row, directory, issue=True)),
         "labels": [row["severity"]], "owner": row["owner"]}
        for row in report["findings"]
        if row["severity"] in {"blocker", "major"} and row["status"] not in CLOSED
    ]
