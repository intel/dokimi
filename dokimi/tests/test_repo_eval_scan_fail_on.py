# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo-eval.yml: the `scan-fail-on` input turns a failed claim of `repo scan` into a failed job.

Empty (the default) keeps the scan report only. `fail` passes `--fail-on fail`. Any other value is refused
before dokimi runs. The value reaches the step through `env:`, never by interpolation into `run:`.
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
if [ "$1 $2" = "repo scan" ]; then exit "$SCAN_STATUS"; fi
"""


def _workflow() -> dict:
    return yaml.safe_load(REPO_EVAL.read_text(encoding="utf-8"))


def _scan_step() -> dict:
    return next(s for s in _workflow()["jobs"]["scan"]["steps"] if s.get("name") == "repo scan")


def _run_step(tmp_path: Path, scan_fail_on: str, scan_status: int = 0) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Runs the step's script as the runner does, against a fake `dokimi` that records each call."""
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
           "MANIFEST": ".github/dokimi/repo.yaml", "SCAN_FAIL_ON": scan_fail_on}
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
