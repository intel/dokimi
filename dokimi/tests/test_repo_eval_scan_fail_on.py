# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo-eval.yml: the `scan-fail-on` input turns a failed claim of `repo scan` into a failed job.

Empty (the default) keeps the scan report only. `fail` passes `--fail-on fail`. Any other value is refused
before dokimi runs. The value reaches the step through `env:`, never by interpolation into `run:`.
`scan-baseline: base` (#1878) scans the base of a pull request first and gives the head scan that report.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
REPO_EVAL = ROOT / ".github/workflows/repo-eval.yml"
FAKE_DOKIMI = """#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
pwd >> "$CWDS"
if [ "$1 $2" = "repo scan" ]; then
  case "$3" in .@*) exit "$BASE_STATUS";; esac
  exit "$SCAN_STATUS"
fi
"""
MANIFEST = ".github/dokimi/repo.yaml"


def _workflow() -> dict:
    return yaml.safe_load(REPO_EVAL.read_text(encoding="utf-8"))


def _scan_step() -> dict:
    return next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "repo scan")


def _run_step(tmp_path: Path, scan_fail_on: str, scan_status: int = 0, scan_baseline: str = "",
              event: str = "push", base_status: int = 0) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Runs the step's script as the runner does, against a fake `dokimi` that records each call. The scan of the
    base (`.@<sha>`) exits `base_status`, the scan of the checkout `scan_status`."""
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
           "SCAN_BASELINE": scan_baseline, "EVENT": event}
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
    assert "${{" not in _scan_step()["run"]
    text = REPO_EVAL.read_text(encoding="utf-8")
    assert text.count("inputs.scan-baseline") == 2  # the step's env and the checkout's fetch-depth
    assert "inputs.scan-baseline" in steps[0]["with"]["fetch-depth"]


def _expression_value(expr: str, names: dict[str, str]) -> int | bool:
    """The value of a `${{ a == 'x' && b == 'y' && 2 || 1 }}` expression: `||` of `&&` chains, a term an equality
    of a context name with a quoted literal, or an integer. Like the runner's, a chain is its first falsy term or its last."""
    assert expr.startswith("${{ ") and expr.endswith(" }}")

    def term(text: str) -> int | bool:
        left, eq, right = text.strip().partition(" == ")
        return names[left] == right.strip("'") if eq else int(left)

    value: int | bool = False
    for chain in expr[4:-3].split("||"):
        terms = [term(t) for t in chain.split("&&")]
        value = next((t for t in terms if not t), terms[-1])
        if value:
            return value
    return value


@pytest.mark.parametrize(("baseline", "event", "depth"), [
    ("base", "pull_request", 2), ("base", "push", 1), ("base", "workflow_dispatch", 1), ("base", "schedule", 1),
    ("base", "merge_group", 1), ("", "pull_request", 1), ("", "push", 1), ("head", "pull_request", 1)])
def test_the_checkout_is_two_commits_deep_only_for_base_on_a_pull_request(baseline: str, event: str, depth: int) -> None:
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


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule", "merge_group"])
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
