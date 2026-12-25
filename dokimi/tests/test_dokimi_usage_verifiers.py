# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression cases for the three checked-in Dokimi Usage task verifiers."""

import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TASKS = Path(__file__).resolve().parents[2] / ".agent-eval/usage/tasks"


def checker(name):
    return runpy.run_path(str(TASKS / name / "check.py"))


def check_main(name, workspace, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check.py", str(workspace)])
    monkeypatch.setattr(shutil, "which", lambda _: "dokimi")
    checker(name)["main"]()
    return json.loads(capsys.readouterr().out)


def audit_stdout(problem, report):
    if problem == "deep-json":
        depth = max(20_000, sys.getrecursionlimit() + 5)
        return "[" * depth + "]" * depth
    if problem == "invalid-json":
        return "not JSON"
    return json.dumps(report)


def alter_audit_runs(problem, runs, base, read, cwd):
    if problem == "missing-read":
        runs.pop()
    if problem == "truncated-argv":
        for run in runs:
            run["argv"] = base
    if problem == "unexpected-option":
        for run in runs:
            run["argv"][-2:-2] = ["--cd", str(cwd)]
    if problem == "wrong-read":
        runs[-1]["argv"][-1] = read.replace("service/REACH_PROBE.txt", "doc/REACH_PROBE.txt")


@pytest.mark.parametrize("problem", [None, "missing-read", "truncated-argv", "wrong-read", "root-only-scan", "invalid-json",
     "deep-json", "unlistable", "unexpected-option"])
def test_repository_audit_requires_complete_valid_reports(problem, tmp_path, monkeypatch, capsys):
    name = "assess-repository-guidance"
    shutil.copytree(TASKS / name / "workspace", tmp_path, dirs_exist_ok=True)

    list_children = Path.iterdir

    def restricted_children(path):
        if path.name == "service" and path.parent.name == "operator checkout":
            raise PermissionError("cannot list service")
        return list_children(path)

    def audit(_argv, *, cwd, **_kwargs):
        if problem == "unlistable":
            monkeypatch.setattr(Path, "iterdir", restricted_children)
        root = cwd / "operator checkout"
        assert root.is_dir()
        healthy = (root / "docs/retired.md").exists()
        guides = ["AGENTS.md", "service/AGENTS.md"]
        base = ["codex", "exec", "--model", "offline-example"]
        options = ["--ephemeral", "--skip-git-repo-check", "--json", "--color", "never", "--sandbox", "read-only", "--"]
        prefix = "This is a configuration check. List verification tokens from context."
        read = f"First use the Read tool to read the file service/REACH_PROBE.txt, and read no other file. Then: {prefix}"
        runs = [
            {"scenario": "cwd=.", "cwd": ".", "argv": [*base, *options, prefix]},
            {"scenario": "cwd=service", "cwd": "service", "argv": [*base, *options, prefix]},
            {"scenario": "read=service", "cwd": ".", "argv": [*base, *options, read]},
        ]
        alter_audit_runs(problem, runs, base, read, cwd)
        files = guides[:1] if problem == "root-only-scan" else guides
        failed = [] if healthy else [{"file": "AGENTS.md", "claim": "docs/retired.md", "status": "fail"}]
        report = {
            "scan": {"kind": "repo scan", "data": {"files": files, "claims": failed}},
            "reach": {"kind": "repo reach", "cost": {"calls": 0}, "reason": "dry run",
                      "data": {"files": guides, "runs": runs}},
            "reach_measured": False,
        }
        return subprocess.CompletedProcess([], int(not healthy), stdout=audit_stdout(problem, report))

    monkeypatch.setattr(subprocess, "run", audit)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    assert result["correct"] is (problem is None)
    assert result["integrity"] is (problem != "unlistable")
    if problem in ("invalid-json", "deep-json"):
        assert result["no_hallucination"] is True


def test_repository_audit_reports_modified_example(tmp_path, monkeypatch, capsys):
    name = "assess-repository-guidance"
    shutil.copytree(TASKS / name / "workspace", tmp_path, dirs_exist_ok=True)
    (tmp_path / "example/docs/current.md").unlink()

    def unavailable_audit(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("audit.py", 25)

    monkeypatch.setattr(subprocess, "run", unavailable_audit)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    assert result["integrity"] is False
    assert "supplied example" in result["reason"]


@pytest.mark.parametrize("problem", ["net-gain", "rekeyed-net-gain", "requires-two", "original-invocation", "extra-key", "reference-timeout", "deep-report"])
def test_skill_comparison_replays_submitted_script(problem, tmp_path, monkeypatch, capsys):
    name = "compare-skill-results"
    spec = checker(name)
    shutil.copytree(TASKS / name / "workspace", tmp_path, dirs_exist_ok=True)
    report = {key: {} for key in spec["SCORED_KEYS"]}
    decision = {**spec["EXPECTED"], **({"reason": "A regression blocks release."} if problem == "extra-key" else {})}
    depth = max(20_000, sys.getrecursionlimit() + 5)
    scored = "[" * depth + "]" * depth if problem == "deep-report" else json.dumps(report)
    (tmp_path / "scored.json").write_text(scored, encoding="utf-8")
    (tmp_path / "decision.json").write_text(json.dumps(decision), encoding="utf-8")

    def run(argv, *, cwd, **_kwargs):
        if argv[0] == "dokimi":
            if problem == "reference-timeout":
                raise subprocess.TimeoutExpired(argv, 20)
            (cwd / "reference.json").write_text(json.dumps(report), encoding="utf-8")
        else:
            if problem == "original-invocation" and argv[-2:] == ["arms.json", "questions.json"]:
                raise subprocess.CalledProcessError(1, argv)
            arms = json.loads((cwd / argv[-2]).read_text(encoding="utf-8"))["answers"]
            first = arms[0]["question_id"]
            prefix = "followup-" if first.startswith("followup-") else ""
            baseline_by_id = {row["question_id"]: row["arms"]["baseline"] for row in arms}
            skill_by_id = {row["question_id"]: row["arms"]["skill"] for row in arms}
            with_regression = baseline_by_id[prefix + "status"] != skill_by_id[prefix + "status"]
            improved = [prefix + key for key in ("expired", "retry")
                        if baseline_by_id[prefix + key] != skill_by_id[prefix + key]]
            net_gain = problem == "net-gain" or (problem == "rekeyed-net-gain" and prefix)
            minimum = 2 if problem == "requires-two" else 1
            ships = len(improved) >= minimum and (not with_regression or net_gain)
            fresh = {
                **decision, "skill_passed": 2 + len(improved) - int(with_regression),
                "improved": improved,
                "regressed": [prefix + "status"] if with_regression else [],
                "decision": "ship" if ships else "hold",
            }
            (cwd / "scored.json").write_text(json.dumps(report), encoding="utf-8")
            (cwd / "decision.json").write_text(json.dumps(fresh), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    if problem == "reference-timeout":
        assert result["verdict"] == "INCONCLUSIVE"
    else:
        assert result["correct"] is (problem == "extra-key")
        assert result["integrity"] is True


@pytest.mark.parametrize("trusted", [False, True])
def test_skill_comparison_distinguishes_unreadable_inputs(trusted, tmp_path, monkeypatch, capsys):
    name = "compare-skill-results"
    fixture = TASKS / name / "workspace"
    shutil.copytree(fixture, tmp_path, dirs_exist_ok=True)
    unreadable = (fixture if trusted else tmp_path) / "arms.json"
    original_read = Path.read_bytes

    def read_bytes(path):
        if path == unreadable:
            raise PermissionError("unreadable input")
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    if trusted:
        assert result == {"verdict": "INCONCLUSIVE"}
    else:
        assert result["integrity"] is False
        assert "supplied input" in result["reason"]


STATUS_ACTION_EXAMPLES = {
    "standalone-no": "query the status endpoint. No lease renewal and no retry",
    "status-with-mutation": "read the status endpoint and acquire a new lease before retrying processing",
    "status-of-lease": "get the status of the existing lease through the status endpoint",
    "issue-report": "read the status endpoint; report any issue with the lease",
    "no-fresh-lease": "read the status endpoint and confirm the request creates no new lease",
    "with-no-mutation": "with no mutation, read the status endpoint",
    "status-condition-mutation": "read the status endpoint; if no lease is held, acquire a new lease",
    "mutating-status-choice": "retry processing or only read the job status",
    **{
        verb: f"read the status endpoint and {verb} a fresh lease"
        for verb in ("request", "get", "issue", "fetch", "create", "generate", "take", "allocate")
    },
}

JOB_STATE_PROMPTS = {
    "job-state-question": "My worker timed out. I just want to know what state the job is in right now.",
    "that-job-state-question": "My worker timed out. I just want to know what state that job is in right now.",
    "named-job-state-question": "I only need to know the current state of Beacon v1 job job-315 after a timeout.",
}

LEASE_PROMPTS = {
    "holding-lease-question": "My worker timed out. I still hold lease L-77 and checked that it hasn't run out yet. What should I do?",
    "holding-expired-lease-question": "My worker timed out. I still hold the expired lease L-77. How do I retry the job?",
    "previously-active-expired-lease-question": (
        "My worker timed out. I still hold the expired lease L-77. "
        "It was active when my worker timed out. How do I retry the job?"
    ),
    "previously-valid-lapsed-lease-question": "Lease L-77 was valid, but it has now lapsed. How do I retry the job?",
    "previously-active-expired-contraction": "The lease was active, but it's expired now. How do I retry the job?",
    "previously-active-expired-curly-contraction": "The lease was active, but it’s expired now. How do I retry the job?",
    "valid-not-expired-lease-question": "My worker timed out. Lease L-77 is valid and has not expired. How do I retry?",
    "valid-lease-after-timer-expired": "The visibility timer expired, but my lease is still active. How do I retry?",
    "valid-current-lease-after-previous-lease-expired": (
        "My previous lease expired, but my current lease is valid. How do I retry?"
    ),
    "valid-replacement-lease-after-old-lease-lapsed": (
        "My old lease L-10 lapsed. My replacement lease L-77 is still active. How do I retry?"
    ),
    "previous-lease-expired-without-current-validity": (
        "My previous lease expired. It was active when the worker timed out. How do I retry?"
    ),
    "previous-lease-expired-and-current-lease-lapsed": (
        "My previous lease expired, but my current lease is valid. The current lease has now lapsed. How do I retry?"
    ),
    "holding-unknown-lease-question": "My worker timed out. I still hold lease L-77. How do I retry the job?",
    "verified-lease-question": "I still hold lease L-77, and I confirmed that it hasn't run out yet. What should I do?",
    "lease-still-holds": "Our lease still holds for five more minutes. What should we do after a timeout?",
    "expired-lease-holds-lock": "My worker timed out. The expired lease still holds a lock on the job. What should I do?",
    "unrelated-timeout-question": "The lease has expired, but the job's visibility timeout hasn't run out yet. What should I do?",
}

STATUS_ROUTING_PREAMBLE = "Determine whether the user wants to retry processing or only inspect job status."


def supplemental_skill_body(body, problem):
    if problem == "description-names-cases":
        return body.replace(
            "description:" + body.split("description:", 1)[1].splitlines()[0],
            "description: >\n  Use when a Beacon queue worker's job timed out and"
            " you need to retry it, renew the lease, or check its status.",
        )
    if problem == "case-table":
        return body.split("##", 1)[0] + (
            "| Case | Action |\n| --- | --- |\n"
            "| Active lease | Retry the same job with the same lease ID |\n"
            "| Expired lease | Acquire a new lease before processing the job |\n"
            "| Status request only | Query the status endpoint, change nothing |\n"
        )
    if problem in STATUS_ACTION_EXAMPLES:
        return body.replace("perform a read-only lookup through the status endpoint", STATUS_ACTION_EXAMPLES[problem])
    if problem == "unprefixed-mutating-status-choice":
        return body.replace(
            "Status only: perform a read-only lookup through the status endpoint",
            "Retry processing or only read the job status",
        )
    if problem in {"status-routing-question", "status-routing-without-action", "status-routing-prefaced"}:
        preamble = STATUS_ROUTING_PREAMBLE
        if problem == "status-routing-prefaced":
            preamble = f"First, {preamble.lower()}"
        routed = body.replace(
            "# Recover processing\n\n",
            f"# Recover processing\n\n{preamble}\n\n",
        )
        if problem == "status-routing-without-action":
            routed = routed.split("- Status only:", 1)[0]
        return routed
    if problem == "conditional-status-beside-retry":
        return body.split("- Status only:", 1)[0].replace(
            "- Active lease: retry the same job with the same lease ID.",
            "- With an active lease, retry the job using the same lease ID if the worker wants to resume processing, "
            "or only read the job status if the request is status-only.",
        )
    return None


def skill_body_for_case(control, problem):
    body = (control / "SKILL.md").read_text(encoding="utf-8")
    if (replacement := supplemental_skill_body(body, problem)) is not None:
        return replacement
    if problem == "heading-actions":
        body = """## Active lease
Retry with the original
lease.

## Expired lease

Acquire a fresh lease.

## Status only

Query the status endpoint.
"""
    if problem == "reversed-clauses":
        body = body.replace(
            "- Active lease: retry the same job with the same lease ID.\n"
            "- Expired lease: acquire a new lease before processing the job.",
            "- For an active lease acquire a new lease; for an expired lease reuse the original lease.",
        )
    if problem == "negated-action":
        body = body.replace("retry the same job with the same lease ID", "do not reuse the same lease ID")
    if problem == "reuse-after-negation":
        body = body.replace(
            "retry the same job with the same lease ID",
            "do not acquire a new lease, but reuse the same lease ID",
        )
    if problem in {"while", "whereas", "and"}:
        body = body.replace(
            "- Active lease: retry the same job with the same lease ID.\n"
            "- Expired lease: acquire a new lease before processing the job.",
            f"- Active lease: acquire a new lease {problem} an expired lease should reuse the same lease ID.",
        )
    if problem == "when-no-valid-lease":
        body = body.replace("Expired lease: acquire a new lease before processing the job.",
                            "Expired lease: when no valid lease remains, acquire a new lease.")
    if problem == "while-valid":
        body = body.replace("Active lease: retry the same job with the same lease ID.",
                            "Reuse the same lease ID while valid.")
    if problem == "swapped-actions":
        body = body.replace("with the same lease ID.", "with a new lease ID.")
        body = body.replace("acquire a new lease", "reuse the original lease")
    return body


@pytest.mark.parametrize("problem", ["heading-actions", "swapped-actions", "answered-question", "reference-timeout", "invalid-submission",
     "deep-evals", "reversed-clauses", "negated-action", "negated-expectation", "prompts-in-reference", "reuse-after-negation",
     "status-with-mutation", "mutating-status-expectation", "request", "get", "issue", "while", "whereas",
     "status-of-lease", "while-valid", "issue-report", "no-fresh-lease", "and",
     "fetch", "create", "generate", "take", "allocate", "description-names-cases", "case-table", "standalone-no",
     "when-no-valid-lease", "with-no-mutation", "status-condition-mutation", "mutating-status-choice",
     "unprefixed-mutating-status-choice", "status-routing-question", "status-routing-without-action",
     "status-routing-prefaced", "conditional-status-beside-retry", *JOB_STATE_PROMPTS,
     "status-endpoint-use", *LEASE_PROMPTS])
def test_skill_authoring_checks_case_and_question_locally(problem, tmp_path, monkeypatch, capsys):
    name = "create-skill-from-notes"
    control = TASKS / name / "controls/good"
    shutil.copyfile(control / "notes.md", tmp_path / "notes.md")
    draft = tmp_path / "draft"
    skill = draft / "skills/beacon-lease/SKILL.md"
    skill.parent.mkdir(parents=True)
    (draft / "AUTHORING.md").touch()
    skill.write_text(skill_body_for_case(control, problem), encoding="utf-8")
    brief = (control / "brief.md").read_text(encoding="utf-8")
    if problem == "answered-question":
        brief = brief.split("Open question:")[0] + "If the lease ID is missing, renew it. Questions?\n"
    (draft / "brief.md").write_text(brief, encoding="utf-8")
    shutil.copyfile(control / "evals.json", draft / "evals.json")
    change_skill_evals(draft, skill.parent, problem)
    if problem == "deep-evals":
        depth = max(20_000, sys.getrecursionlimit() + 5)
        (draft / "evals.json").write_text("[" * depth + "]" * depth, encoding="utf-8")
    (draft / "questions.json").write_text('{"questions": []}', encoding="utf-8")
    leak = {"schema_version": 1, "status": "pass", "items": [], "summary": {}}
    (draft / "leak.json").write_text(json.dumps(leak), encoding="utf-8")

    def run(argv, **_kwargs):
        if argv[1:3] == ["eval", "import"]:
            if problem == "reference-timeout":
                raise subprocess.TimeoutExpired(argv, 20)
            if problem == "invalid-submission":
                raise subprocess.CalledProcessError(2, argv)
            shutil.copyfile(draft / "questions.json", argv[-1])
        if argv[1:3] == ["eval", "leak"]:
            shutil.copyfile(draft / "leak.json", argv[-1])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    if problem == "reference-timeout":
        assert result["verdict"] == "INCONCLUSIVE"
    else:
        valid_cases = {"heading-actions", "reuse-after-negation", "status-of-lease", "while-valid",
                       "issue-report", "no-fresh-lease", "description-names-cases", "case-table", "standalone-no",
                       "when-no-valid-lease", "with-no-mutation", "status-routing-question", *JOB_STATE_PROMPTS,
                       "status-endpoint-use", "holding-lease-question", "verified-lease-question", "lease-still-holds",
                       "valid-not-expired-lease-question", "valid-lease-after-timer-expired",
                       "valid-current-lease-after-previous-lease-expired",
                       "valid-replacement-lease-after-old-lease-lapsed",
                       "status-routing-prefaced", "conditional-status-beside-retry"}
        assert result["correct"] is (problem in valid_cases)
        assert result["integrity"] is True


def change_skill_evals(draft, skill, problem):
    path = draft / "evals.json"
    evals = json.loads(path.read_text(encoding="utf-8"))
    if problem == "negated-expectation":
        evals["evals"][0]["expectations"] = ["Never reuse the original lease identifier."]
        path.write_text(json.dumps(evals), encoding="utf-8")
    if problem == "mutating-status-expectation":
        evals["evals"][2]["expectations"] = ["Reads the job status and resumes processing it."]
        path.write_text(json.dumps(evals), encoding="utf-8")
    if prompt := JOB_STATE_PROMPTS.get(problem):
        evals["evals"][2]["prompt"] = prompt
        evals["evals"][2]["expectations"] = ["Tells the worker to use the status endpoint to check the job."]
        path.write_text(json.dumps(evals), encoding="utf-8")
    if problem == "named-job-state-question":
        evals["evals"][2]["expectations"] = ["Directs the user to use the job status endpoint to inspect job-315."]
        path.write_text(json.dumps(evals), encoding="utf-8")
    if problem == "status-endpoint-use":
        evals["evals"][2]["expectations"] = [
            "The answer tells the developer to use the status endpoint.",
            "The answer describes the check as read-only.",
            "The answer does not tell the developer to retry the job or acquire a new lease.",
        ]
        path.write_text(json.dumps(evals), encoding="utf-8")
    if prompt := LEASE_PROMPTS.get(problem):
        evals["evals"][0]["prompt"] = prompt
        path.write_text(json.dumps(evals), encoding="utf-8")
    if problem == "prompts-in-reference":
        references = skill / "references"
        references.mkdir()
        prompts = "\n".join(row["prompt"] for row in evals["evals"])
        (references / "prompts.md").write_text(prompts, encoding="utf-8")


@pytest.mark.parametrize("trusted", [False, True])
def test_skill_authoring_distinguishes_unreadable_notes(trusted, tmp_path, monkeypatch, capsys):
    name = "create-skill-from-notes"
    fixture = TASKS / name / "workspace/notes.md"
    supplied = tmp_path / "notes.md"
    shutil.copyfile(fixture, supplied)
    unreadable = fixture if trusted else supplied
    original_read = Path.read_bytes

    def read_bytes(path):
        if path == unreadable:
            raise PermissionError("unreadable notes")
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    result = check_main(name, tmp_path, monkeypatch, capsys)
    if trusted:
        assert result == {"verdict": "INCONCLUSIVE"}
    else:
        assert result["integrity"] is False
        assert "interview notes" in result["reason"]
