# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo-eval.yml: the `scan-fail-on` input turns a failed claim of `repo scan` into a failed job.

Empty (the default) keeps the scan report only. `fail` passes `--fail-on fail`. Any other value is refused
before dokimi runs. The value reaches the step through `env:`, never by interpolation into `run:`.
`scan-baseline: base` (#1878) scans the base of a pull request first and gives the head scan that report. On a push
(#2103) it scans `github.event.before` and gates the head both without and with that report. In a merge queue (#2071) it
scans the merge group's parent, `merge_group.base_sha`, when that is `HEAD^1`, and gates the head once, with that report.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CLI = Path(__file__).resolve().parents[1] / "cli.py"
REPO_EVAL = ROOT / ".github/workflows/repo-eval.yml"
FAKE_DOKIMI = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
pwd >> "$CWDS"
if [ "$1 $2" = "repo scan" ]; then
  case "$3" in .@*) exit "$BASE_STATUS";; esac
  case "$*" in *--baseline*) exit "$SCAN_STATUS";; esac
  exit "${UNBASED_STATUS:-$SCAN_STATUS}"
fi
"""
MANIFEST = ".github/dokimi/repo.yaml"


def _workflow() -> dict:
    return yaml.safe_load(REPO_EVAL.read_text(encoding="utf-8"))


def _scan_step() -> dict:
    return next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "repo scan")


def _run_step(tmp_path: Path, scan_fail_on: str, scan_status: int = 0, scan_baseline: str = "",
              event: str = "push", base_status: int = 0, before: str = "",
              unbased_status: int | None = None, scan_online: str = "",
              queue_base: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
    """Runs the step's script as the runner does, against a fake `dokimi` that records each call. The scan of the
    base (`.@<sha>`) exits `base_status`, the scan of the checkout `scan_status`; with `unbased_status`, a scan of the
    checkout without `--baseline` exits that instead."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "dokimi"
    fake.write_text(FAKE_DOKIMI, encoding="utf-8")
    fake.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(_scan_step()["run"], encoding="utf-8")
    calls = tmp_path / "calls.txt"
    calls.write_text("", encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(calls), "CWDS": str(tmp_path / "cwds.txt"),
           "SCAN_STATUS": str(scan_status), "RUNNER_TEMP": str(tmp_path),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
           "BASE_STATUS": str(base_status), "MANIFEST": MANIFEST, "SCAN_FAIL_ON": scan_fail_on,
           "SCAN_BASELINE": scan_baseline, "SCAN_ONLINE": scan_online, "EVENT": event, "BEFORE": before,
           "QUEUE_BASE": queue_base}
    if unbased_status is not None:
        env["UNBASED_STATUS"] = str(unbased_status)
    work = tmp_path / "work"  # the checkout: not RUNNER_TEMP
    work.mkdir(exist_ok=True)
    result = subprocess.run(["bash", "-e", "-o", "pipefail", str(script)], env=env, cwd=work,
                            capture_output=True, text=True)
    return result, calls.read_text(encoding="utf-8").splitlines()


def test_the_input_is_an_optional_string_that_defaults_to_report_only() -> None:
    declared = _workflow()[True]["workflow_call"]["inputs"]["scan-fail-on"]
    assert declared["type"] == "string"
    assert declared["default"] == ""
    assert declared["required"] is False


def test_the_value_reaches_the_step_through_env_and_nowhere_else() -> None:
    assert _scan_step()["env"]["SCAN_FAIL_ON"] == "${{ inputs.scan-fail-on }}"
    text = REPO_EVAL.read_text(encoding="utf-8")
    assert text.count("inputs.scan-fail-on") == 1


def test_an_empty_value_runs_the_scan_without_a_gate(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "")
    assert result.returncode == 0, result.stderr
    scan = next(c for c in calls if c.startswith("repo scan"))
    assert "--fail-on" not in scan


def test_fail_passes_the_gate_to_the_scan(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "fail")
    assert result.returncode == 0, result.stderr
    scan = next(c for c in calls if c.startswith("repo scan"))
    assert "--fail-on fail" in scan


@pytest.mark.parametrize("value", ["Fail", "warn", "fail ; touch x"])
def test_any_other_value_is_refused_before_dokimi_runs(tmp_path: Path, value: str) -> None:
    result, calls = _run_step(tmp_path, value)
    assert result.returncode == 1
    assert "title=scan-fail-on::" in result.stdout
    assert calls == []
    assert not (tmp_path / "x").exists()


def test_a_failed_gate_fails_the_step_after_the_summary_and_the_annotations(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "fail", scan_status=1)
    assert result.returncode == 1
    assert [c.split()[:2] for c in calls] == [["repo", "scan"], ["report", "summary"], ["report", "summary"]]
    assert calls[2].endswith("--format annotations")


def test_the_summary_and_the_annotations_read_the_report_by_its_name_from_the_temp_directory(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "")
    assert result.returncode == 0, result.stderr
    assert calls[1:] == ["report summary repo-scan.json", "report summary repo-scan.json --format annotations"]
    cwds = (tmp_path / "cwds.txt").read_text(encoding="utf-8").splitlines()
    assert cwds[1:] == [str(tmp_path.resolve())] * 2  # RUNNER_TEMP, where the file is, so the Source column is its name
    assert cwds[0] != cwds[1]  # the scan itself runs in the checkout


def test_the_validate_job_reads_its_document_by_name_from_the_temp_directory(tmp_path: Path) -> None:
    step = next(s for s in _workflow()["jobs"]["validate"]["steps"] if s.get("name") == "eval check --schema-only")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "dokimi").write_text(FAKE_DOKIMI, encoding="utf-8")
    (bin_dir / "dokimi").chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(tmp_path / "calls.txt"),
           "CWDS": str(tmp_path / "cwds.txt"), "SCAN_STATUS": "0", "RUNNER_TEMP": str(tmp_path),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"), "MANIFEST": "m.yaml"}
    result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], env=env, cwd=work,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert calls[2:] == ["report summary validate.json", "report summary validate.json --format annotations"]
    cwds = (tmp_path / "cwds.txt").read_text(encoding="utf-8").splitlines()
    assert cwds[2:] == [str(tmp_path.resolve())] * 2


def _git(work: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=work,
                          check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _merge_repo(work: Path, base_has_manifest: bool) -> str:
    """A repository whose HEAD is a merge commit, as a pull request's checkout is; returns its first parent, the base."""
    work.mkdir(exist_ok=True)
    _git(work, "init", "-q", "-b", "main")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    (work / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    if base_has_manifest:
        (work / MANIFEST).write_text("id: x\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "base")
    base = _git(work, "rev-parse", "HEAD")
    _git(work, "checkout", "-q", "-b", "pr")
    (work / MANIFEST).write_text("id: x\n", encoding="utf-8")
    (work / "AGENTS.md").write_text("pr\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "pr")
    _git(work, "checkout", "-q", "--detach", base)
    _git(work, "merge", "--no-ff", "-q", "-m", "merge", "pr")
    assert _git(work, "rev-parse", "HEAD^1") == base
    return base


def _scans(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("repo scan")]


def test_the_baseline_input_is_an_optional_string_that_defaults_to_empty() -> None:
    declared = _workflow()[True]["workflow_call"]["inputs"]["scan-baseline"]
    assert declared["type"] == "string"
    assert declared["default"] == ""
    assert declared["required"] is False


def test_the_baseline_value_reaches_the_step_through_env_and_the_checkout_depth_only() -> None:
    steps = _workflow()["jobs"]["scan"]["steps"]
    assert _scan_step()["env"]["SCAN_BASELINE"] == "${{ inputs.scan-baseline }}"
    assert _scan_step()["env"]["EVENT"] == "${{ github.event_name }}"
    assert _scan_step()["env"]["BEFORE"] == "${{ github.event.before }}"
    assert _scan_step()["env"].get("QUEUE_BASE") == "${{ github.event.merge_group.base_sha }}"
    assert "${{" not in _scan_step()["run"]
    text = REPO_EVAL.read_text(encoding="utf-8")
    # the step's env, and the checkout's fetch-depth three times: its pull_request, push and merge_group chains
    assert text.count("inputs.scan-baseline") == 4
    assert steps[0]["with"]["fetch-depth"].count("inputs.scan-baseline") == 3


def _expression_value(expr: str, names: dict[str, str]) -> int | bool | str:
    """The value of a `${{ a == 'x' && b == 'y' && 2 || 1 }}` expression: `||` of `&&` chains, a term an equality
    of a context name with a quoted literal, an integer or a quoted literal. Like the runner's, a chain is its first
    falsy term or its last."""
    assert expr.startswith("${{ ") and expr.endswith(" }}")

    def term(text: str) -> int | bool | str:
        left, eq, right = text.strip().partition(" == ")
        if eq:
            return names[left] == right.strip("'")
        return left.strip("'") if left.startswith("'") else int(left)

    value: int | bool | str = False
    for chain in expr[4:-3].split("||"):
        terms = [term(t) for t in chain.split("&&")]
        value = next((t for t in terms if not t), terms[-1])
        if value:
            return value
    return value


@pytest.mark.parametrize(("baseline", "event", "depth"), [
    ("base", "pull_request", 2), ("base", "push", "0"), ("base", "workflow_dispatch", 1), ("base", "schedule", 1),
    ("base", "merge_group", 2), ("", "pull_request", 1), ("", "push", 1), ("", "merge_group", 1),
    ("head", "pull_request", 1), ("head", "push", 1), ("head", "merge_group", 1)])
def test_the_checkout_is_two_deep_for_base_on_a_pull_request_and_whole_for_base_on_a_push(
        baseline: str, event: str, depth: int | str) -> None:
    expr = _workflow()["jobs"]["scan"]["steps"][0]["with"]["fetch-depth"]
    assert _expression_value(expr, {"inputs.scan-baseline": baseline, "github.event_name": event}) == depth


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_an_empty_baseline_keeps_the_calls_as_they_are(tmp_path: Path, event: str) -> None:
    result, calls = _run_step(tmp_path, "", event=event)
    assert result.returncode == 0, result.stderr
    assert calls == [f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness.json --json",
                     "report summary repo-scan.json", "report summary repo-scan.json --format annotations"]


def test_base_on_a_pull_request_scans_the_first_parent_and_gives_the_head_scan_that_report(tmp_path: Path) -> None:
    base = _merge_repo(tmp_path / "work", base_has_manifest=True)
    result, calls = _run_step(tmp_path, "", scan_baseline="base", event="pull_request")
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [
        f"repo scan .@{base} --manifest {MANIFEST} --out {tmp_path}/repo-baseline.json",
        f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness.json --json "
        f"--baseline {tmp_path}/repo-baseline.json"]
    assert [c.split()[:2] for c in calls] == [["repo", "scan"], ["repo", "scan"], ["report", "summary"], ["report", "summary"]]


def test_base_with_a_gate_gives_the_head_scan_both_flags_and_the_base_scan_neither(tmp_path: Path) -> None:
    _merge_repo(tmp_path / "work", base_has_manifest=True)
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="pull_request")
    assert result.returncode == 0, result.stderr
    base_scan, head_scan = _scans(calls)
    assert "--fail-on" not in base_scan and "--baseline" not in base_scan
    assert "--fail-on fail" in head_scan and f"--baseline {tmp_path}/repo-baseline.json" in head_scan


@pytest.mark.parametrize("event", ["workflow_dispatch", "schedule"])
def test_base_changes_nothing_on_another_event(tmp_path: Path, event: str) -> None:
    _merge_repo(tmp_path / "work", base_has_manifest=True)
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event=event)
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness.json --json --fail-on fail"]
    assert "scan-baseline" not in result.stdout


def test_a_base_without_the_manifest_is_a_notice_and_a_scan_without_a_baseline(tmp_path: Path) -> None:
    _merge_repo(tmp_path / "work", base_has_manifest=False)
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="pull_request")
    assert result.returncode == 0, result.stderr
    assert f"::notice title=scan-baseline::the base commit has no {MANIFEST}" in result.stdout
    assert _scans(calls) == [f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness.json --json --fail-on fail"]


def test_a_failed_scan_of_the_base_is_a_warning_and_the_head_scan_runs_without_a_baseline(tmp_path: Path) -> None:
    base = _merge_repo(tmp_path / "work", base_has_manifest=True)
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="pull_request", base_status=2)
    assert result.returncode == 0, result.stderr
    assert "::warning title=scan-baseline::the scan of the base commit exited 2" in result.stdout
    base_scan, head_scan = _scans(calls)
    assert base_scan.startswith(f"repo scan .@{base} ")
    assert "--baseline" not in head_scan and "--fail-on fail" in head_scan


def test_a_checkout_without_a_parent_is_a_warning_and_a_scan_without_a_baseline(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "commit", "-q", "--allow-empty", "-m", "only")
    result, calls = _run_step(tmp_path, "", scan_baseline="base", event="pull_request")
    assert result.returncode == 0, result.stderr
    assert "::warning title=scan-baseline::HEAD has no parent commit" in result.stdout
    assert len(_scans(calls)) == 1 and "--baseline" not in calls[0]


@pytest.mark.parametrize("value", ["Base", "head", "base ; touch x"])
def test_any_other_baseline_value_is_refused_before_dokimi_runs(tmp_path: Path, value: str) -> None:
    result, calls = _run_step(tmp_path, "", scan_baseline=value, event="pull_request")
    assert result.returncode == 1
    assert "::error title=scan-baseline::" in result.stdout
    assert calls == []
    assert not (tmp_path / "x").exists()


def test_the_scan_report_upload_names_the_baseline_report() -> None:
    upload = next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "Upload the scan report")
    assert "${{ runner.temp }}/repo-baseline.json" in upload["with"]["path"].splitlines()
    assert upload["with"]["if-no-files-found"] == "ignore"


def test_the_scan_report_upload_names_the_reports_of_the_push_scan_without_the_baseline() -> None:
    upload = next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "Upload the scan report")
    paths = upload["with"]["path"].splitlines()
    assert "${{ runner.temp }}/repo-readiness-no-baseline.json" in paths
    assert "${{ runner.temp }}/repo-scan-no-baseline.json" in paths


def _push_repo(work: Path, before_has_manifest: bool = True) -> str:
    """A branch of two commits, as a push's checkout is; returns the first, the commit the branch held before the push."""
    work.mkdir(exist_ok=True)
    _git(work, "init", "-q", "-b", "main")
    (work / "README.md").write_text("before\n", encoding="utf-8")
    if before_has_manifest:
        (work / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
        (work / MANIFEST).write_text("id: x\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "before")
    before = _git(work, "rev-parse", "HEAD")
    (work / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (work / MANIFEST).write_text("id: x\n", encoding="utf-8")
    (work / "AGENTS.md").write_text("push\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "push")
    return before


def _head_scan(tmp_path: Path, *flags: str) -> str:
    return " ".join([f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness.json --json", *flags])


def test_base_on_a_push_scans_the_commit_before_it_and_gates_the_head_without_and_with_that_report(tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push", before=before)
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [
        f"repo scan .@{before} --manifest {MANIFEST} --out {tmp_path}/repo-baseline.json",
        f"repo scan . --manifest {MANIFEST} --out {tmp_path}/repo-readiness-no-baseline.json --json --fail-on fail",
        _head_scan(tmp_path, "--fail-on fail", f"--baseline {tmp_path}/repo-baseline.json")]
    # the summary and the annotations read the report with the baseline, under the name a pull request's run gives it
    assert calls[3:] == ["report summary repo-scan.json", "report summary repo-scan.json --format annotations"]


def test_a_push_fails_when_only_the_head_scan_without_the_baseline_fails(tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push", before=before,
                              scan_status=0, unbased_status=1)
    assert result.returncode == 1
    # the annotations of the report without the baseline name the failed claim that the baseline holds known
    assert calls[3:] == ["report summary repo-scan.json", "report summary repo-scan.json --format annotations",
                         "report summary repo-scan-no-baseline.json --format annotations"]


def test_a_push_fails_when_only_the_head_scan_with_the_baseline_fails(tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push", before=before,
                              scan_status=1, unbased_status=0)
    assert result.returncode == 1
    assert calls[3:] == ["report summary repo-scan.json", "report summary repo-scan.json --format annotations"]


def test_base_on_a_push_without_a_gate_scans_the_head_once_with_the_baseline(tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "", scan_baseline="base", event="push", before=before)
    assert result.returncode == 0, result.stderr
    assert _scans(calls)[1:] == [_head_scan(tmp_path, f"--baseline {tmp_path}/repo-baseline.json")]


@pytest.mark.parametrize(("before", "case"), [
    ("", "the push names no commit before it (a new branch)"),
    ("0" * 40, "the push names no commit before it (a new branch)"),
    ("0" * 64, "the push names no commit before it (a new branch)"),
    ("deadbeef" * 5, f"the commit before the push, {'deadbeef' * 5}, is not in the clone (a force push)"),
    ("no-manifest", f"the commit before the push has no {MANIFEST}")])
def test_a_push_without_a_usable_commit_before_it_is_a_notice_and_one_scan_without_a_baseline(
        tmp_path: Path, before: str, case: str) -> None:
    first = _push_repo(tmp_path / "work", before_has_manifest=before != "no-manifest")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push",
                              before=first if before == "no-manifest" else before)
    assert result.returncode == 0, result.stderr
    assert f"::notice title=scan-baseline::{case}: scanning without a baseline" in result.stdout
    assert _scans(calls) == [_head_scan(tmp_path, "--fail-on fail")]


def test_a_failed_scan_of_the_commit_before_a_push_is_a_warning_and_one_head_scan_without_a_baseline(
        tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push", before=before, base_status=2)
    assert result.returncode == 0, result.stderr
    assert "::warning title=scan-baseline::the scan of the base commit exited 2" in result.stdout
    assert _scans(calls)[1:] == [_head_scan(tmp_path, "--fail-on fail")]


def _queue_repo(work: Path) -> tuple[str, str]:
    """Two commits on the tip of `main`, HEAD detached at the second; returns the tip and the first commit. In a squash
    queue the first is the group ahead of HEAD's; in a rebase queue both are one pull request's."""
    tip = _push_repo(work)
    first = _git(work, "rev-parse", "HEAD")
    _git(work, "checkout", "-q", "--detach")
    _git(work, "branch", "-f", "main", tip)
    _git(work, "commit", "-q", "--allow-empty", "-m", "second")
    return tip, first


@pytest.mark.parametrize("queue", ["squash, first group", "squash, second group", "merge"])
def test_base_in_a_merge_queue_scans_the_groups_parent_and_gates_the_head_once_with_that_report(
        tmp_path: Path, queue: str) -> None:
    work = tmp_path / "work"
    if queue == "merge":
        parent = _merge_repo(work, base_has_manifest=True)
    else:
        parent = _push_repo(work) if queue == "squash, first group" else _queue_repo(work)[1]
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="merge_group", queue_base=parent)
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [
        f"repo scan .@{parent} --manifest {MANIFEST} --out {tmp_path}/repo-baseline.json",
        _head_scan(tmp_path, "--fail-on fail", f"--baseline {tmp_path}/repo-baseline.json")]
    assert result.stdout.splitlines() == [f"scan-baseline: base commit {parent}, merge_group.base_sha {parent}"]


@pytest.mark.parametrize("case", ["rebase", "empty base_sha", "no parent", "no manifest"])
def test_a_merge_group_without_a_usable_parent_says_why_and_scans_the_head_once_without_a_baseline(
        tmp_path: Path, case: str) -> None:
    work = tmp_path / "work"
    if case == "rebase":
        base_sha, previous = _queue_repo(work)
        said = (f"::warning title=scan-baseline::the first parent of the merge group's head, {previous}, is not "
                f"merge_group.base_sha, {base_sha} (a rebase queue with several commits)")
    elif case == "no parent":
        base_sha = _push_repo(work)
        _git(work, "checkout", "-q", "--detach", base_sha)
        said = "::warning title=scan-baseline::the merge group's head has no parent commit"
    elif case == "no manifest":
        base_sha = _push_repo(work, before_has_manifest=False)
        said = f"::notice title=scan-baseline::the base commit has no {MANIFEST}"
    else:
        _push_repo(work)
        base_sha = ""
        said = "::warning title=scan-baseline::the event names no merge_group.base_sha"
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="merge_group", queue_base=base_sha)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"{said}: scanning without a baseline",
        f"scan-baseline: base commit none, merge_group.base_sha {base_sha or 'empty'}"]
    assert _scans(calls) == [_head_scan(tmp_path, "--fail-on fail")]


def test_a_failed_scan_of_a_merge_groups_parent_is_a_warning_and_one_head_scan_without_a_baseline(tmp_path: Path) -> None:
    parent = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="merge_group", queue_base=parent, base_status=2)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"scan-baseline: base commit {parent}, merge_group.base_sha {parent}",
        "::warning title=scan-baseline::the scan of the base commit exited 2: scanning without a baseline"]
    assert _scans(calls)[1:] == [_head_scan(tmp_path, "--fail-on fail")]


def _issue_repo(work: Path, rename: bool = True, gone: bool = False) -> str:
    """#2103's two pull requests on one main: A names `helpers.py`, B (from the same main) renames `ci/helpers.py`
    when `rename`, else adds a file; with `gone`, main0 also names a `ci/gone.py` that never was. Returns the merge of A."""
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / MANIFEST).parent.mkdir(parents=True)
    (work / MANIFEST).write_text("schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\n"
                                 "guidance:\n  instructions: all\n", encoding="utf-8")
    (work / "ci").mkdir()
    (work / "ci/build.py").write_text("print(1)\n", encoding="utf-8")
    (work / "ci/helpers.py").write_text("print(2)\n", encoding="utf-8")
    (work / "AGENTS.md").write_text("# AGENTS.md\n\n- Build with `ci/build.py`.\n" + ("- Old: `ci/gone.py`.\n" if gone else ""),
                                    encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "main0")
    _git(work, "checkout", "-q", "-b", "a")
    with (work / "AGENTS.md").open("a", encoding="utf-8") as f:
        f.write("- Shared code lives in `helpers.py`.\n")
    _git(work, "commit", "-q", "-am", "A")
    _git(work, "checkout", "-q", "-b", "b", "main")
    if rename:
        _git(work, "mv", "ci/helpers.py", "ci/util.py")
    else:
        (work / "x.txt").write_text("x\n", encoding="utf-8")
        _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "B")
    _git(work, "checkout", "-q", "main")
    _git(work, "merge", "-q", "--no-ff", "a", "-m", "merge A")
    merge_a = _git(work, "rev-parse", "HEAD")
    _git(work, "merge", "-q", "--no-ff", "b", "-m", "merge B")
    return merge_a


def _run_step_with_dokimi(tmp_path: Path, before: str = "", event: str = "push",
                          queue_base: str = "") -> subprocess.CompletedProcess:
    """The step as the runner runs it, with this checkout's dokimi, on `event` with `scan-fail-on: fail`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "dokimi").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{CLI}" "$@"\n', encoding="utf-8")
    (bin_dir / "dokimi").chmod(0o755)
    (tmp_path / "step.sh").write_text(_scan_step()["run"], encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(temp),
           "GITHUB_STEP_SUMMARY": str(temp / "summary.md"), "MANIFEST": MANIFEST, "SCAN_FAIL_ON": "fail",
           "SCAN_BASELINE": "base", "EVENT": event, "BEFORE": before, "QUEUE_BASE": queue_base}
    return subprocess.run(["bash", "-e", "-o", "pipefail", str(tmp_path / "step.sh")], env=env, cwd=tmp_path / "work",
                          capture_output=True, text=True)


def test_the_push_of_two_pull_requests_that_break_a_name_together_fails_on_it(tmp_path: Path) -> None:
    merge_a = _issue_repo(tmp_path / "work")
    result = _run_step_with_dokimi(tmp_path, merge_a)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error file=AGENTS.md,line=4,title=repo scan fail_regressed::AGENTS.md: path: `helpers.py`" in result.stdout


def test_a_push_whose_only_failed_claim_the_commit_before_it_failed_too_fails_with_its_error(tmp_path: Path) -> None:
    merge_a = _issue_repo(tmp_path / "work", rename=False, gone=True)
    result = _run_step_with_dokimi(tmp_path, merge_a)
    assert result.returncode == 1, result.stdout + result.stderr
    # known in the baseline report, which shows it as a notice; the error comes from the report without the baseline
    assert "::error file=AGENTS.md,line=4,title=repo scan fail::AGENTS.md: path: `ci/gone.py`" in result.stdout


def test_a_push_that_opens_a_branch_with_the_two_pull_requests_is_a_notice_and_no_baseline(tmp_path: Path) -> None:
    _issue_repo(tmp_path / "work")
    result = _run_step_with_dokimi(tmp_path, "0" * 40)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::notice title=scan-baseline::the push names no commit before it (a new branch)" in result.stdout


def test_a_merge_group_passes_on_a_failed_claim_its_parent_holds_too(tmp_path: Path) -> None:
    merge_a = _issue_repo(tmp_path / "work", rename=False, gone=True)
    result = _run_step_with_dokimi(tmp_path, event="merge_group", queue_base=merge_a)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "; baseline: 0 new fail, 1 known, 0 fixed" in result.stdout


def test_a_merge_group_fails_on_the_claim_its_entry_breaks(tmp_path: Path) -> None:
    merge_a = _issue_repo(tmp_path / "work")
    result = _run_step_with_dokimi(tmp_path, event="merge_group", queue_base=merge_a)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error file=AGENTS.md,line=4,title=repo scan fail_regressed::AGENTS.md: path: `helpers.py`" in result.stdout


def test_the_online_input_is_an_optional_string_that_defaults_to_offline() -> None:
    declared = _workflow()[True]["workflow_call"]["inputs"]["scan-online"]
    assert declared["type"] == "string"
    assert declared["default"] == ""
    assert declared["required"] is False


def test_the_online_value_reaches_the_step_through_env_and_the_lock_choice_only() -> None:
    assert _scan_step()["env"]["SCAN_ONLINE"] == "${{ inputs.scan-online }}"
    assert REPO_EVAL.read_text(encoding="utf-8").count("inputs.scan-online") == 2  # the env, and the deps of the install


def test_the_scan_job_installs_the_full_lock_only_when_online_is_true() -> None:
    """--online imports httpx, which requirements-core.lock.txt lacks: the job installs the full lock for it."""
    core_lock = (ROOT / "dokimi/requirements-core.lock.txt").read_text(encoding="utf-8")
    assert "\nhttpx==" not in core_lock
    setup = next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "Set up dokimi")
    assert setup["with"]["deps"] == "${{ inputs.scan-online == 'true' && 'full' || 'core' }}"


def test_an_empty_online_value_makes_no_scan_online(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "fail")
    assert result.returncode == 0, result.stderr
    assert "--online" not in " ".join(calls)


def test_true_passes_online_to_the_head_scan(tmp_path: Path) -> None:
    result, calls = _run_step(tmp_path, "fail", scan_online="true")
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [_head_scan(tmp_path, "--fail-on fail", "--online")]


@pytest.mark.parametrize("value", ["True", "false", "1", "true ; touch x"])
def test_any_other_online_value_is_refused_before_dokimi_runs(tmp_path: Path, value: str) -> None:
    result, calls = _run_step(tmp_path, "", scan_online=value)
    assert result.returncode == 1
    assert "title=scan-online::" in result.stdout
    assert calls == []
    assert not (tmp_path / "x").exists()


def test_online_reaches_both_head_scans_of_a_push_and_not_the_scan_of_the_base(tmp_path: Path) -> None:
    before = _push_repo(tmp_path / "work")
    result, calls = _run_step(tmp_path, "fail", scan_baseline="base", event="push", before=before, scan_online="true")
    assert result.returncode == 0, result.stderr
    base_scan, no_baseline_scan, head_scan = _scans(calls)
    assert base_scan.startswith(f"repo scan .@{before} ") and "--online" not in base_scan
    assert no_baseline_scan.endswith("--fail-on fail --online") and "--baseline" not in no_baseline_scan
    assert head_scan.endswith(f"--fail-on fail --online --baseline {tmp_path}/repo-baseline.json")


def test_online_reaches_the_head_scan_of_a_pull_request_and_not_the_scan_of_the_base(tmp_path: Path) -> None:
    base = _merge_repo(tmp_path / "work", base_has_manifest=True)
    result, calls = _run_step(tmp_path, "", scan_baseline="base", event="pull_request", scan_online="true")
    assert result.returncode == 0, result.stderr
    assert _scans(calls) == [
        f"repo scan .@{base} --manifest {MANIFEST} --out {tmp_path}/repo-baseline.json",
        _head_scan(tmp_path, "--online", f"--baseline {tmp_path}/repo-baseline.json")]
