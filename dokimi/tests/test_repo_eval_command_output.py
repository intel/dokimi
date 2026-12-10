# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reusable repo-eval workflow's ``Command output`` step, run for real.

The step's Python is lifted out of ``.github/workflows/repo-eval.yml`` and run over a check directory laid out
as ``eval check`` writes it. It keeps the tail of each command log the artifact uploads, and shows the output of
each failing grade in the job log (a group, inside a stop-commands block) and in the summary.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "repo-eval.yml"
KEEP = 200 * 1024


def _steps() -> list[dict[str, Any]]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return [s for job in doc["jobs"].values() for s in job.get("steps", [])]


def _script() -> str:
    run = next(s for s in _steps() if s.get("name") == "Command output")["run"]
    match = re.search(r"python - <<'PY'\n(.*)\nPY\s*$", run, re.S)
    assert match, "the Command output step is no longer a python heredoc"
    return match.group(1)


def _grade(check: Path, name: str, *, passed: bool | None, commands: list[dict[str, Any]] | None = None) -> Path:
    """A grade directory as ``eval check`` leaves it: a ``grade.json`` and the logs beside it."""
    directory = check / name
    directory.mkdir(parents=True)
    run = {"commands": commands or [], "regression": [], "cleanup": []}
    doc = {
        "schema": "repo_grade.v1",
        "task": name.split("__")[0],
        "grader": "dokimi:command",
        "pass": passed,
        "details": {"run": run},
        "metrics": {},
        "errors": [],
    }
    (directory / "grade.json").write_text(json.dumps(doc), encoding="utf-8")
    return directory


def _failed(rc: int = 1) -> dict[str, Any]:
    return {"name": "build-release", "argv": ["bazel", "build", "//:release"], "rc": rc, "timed_out": False}


def _run(tmp_path: Path) -> tuple[subprocess.CompletedProcess, str, Path]:
    temp = tmp_path / "runner"
    summary = tmp_path / "summary.md"
    env = {**os.environ, "RUNNER_TEMP": str(temp), "GITHUB_STEP_SUMMARY": str(summary)}
    result = subprocess.run(
        [sys.executable, "-c", _script()], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    text = summary.read_text(encoding="utf-8") if summary.exists() else ""
    return result, text, temp / "repo-check" / "check"


def _numbered(count: int, last: str | None = None) -> str:
    lines = [f"line {i}" for i in range(count)]
    if last is not None:
        lines.append(last)
    return "\n".join(lines) + "\n"


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_a_failing_command_shows_the_tail_of_its_stderr_in_a_group_and_the_summary(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    (oracle / "commands" / "commands-0.err").write_text(_numbered(300, "ERROR: missing header"), encoding="utf-8")
    (oracle / "commands" / "commands-0.out").write_text("stdout line\n", encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    assert "::group::build__oracle: build-release (stderr, last 50 lines)" in result.stdout
    assert "ERROR: missing header" in result.stdout
    assert "line 251\n" in result.stdout and "line 249\n" not in result.stdout  # the last 50 lines, no more
    assert "::endgroup::" in result.stdout
    assert "`build__oracle` failed at `build-release`: ERROR: missing header" in summary


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_a_command_log_the_artifact_keeps_is_cut_to_its_last_bytes(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    log = oracle / "commands" / "commands-0.err"
    log.write_text(_numbered(60_000, "FINAL LINE"), encoding="utf-8")  # about 600 KB
    _run(tmp_path)
    kept = log.read_bytes()
    assert len(kept) <= KEEP + 200
    assert kept.startswith(b"[") and b"bytes cut" in kept.split(b"\n", 1)[0]
    assert kept.rstrip().endswith(b"FINAL LINE")
    assert b"line 0\n" not in kept  # the head is what was cut


@pytest.mark.parametrize("ending", ["", "\n"], ids=["unterminated", "newline-terminated"])
def test_a_single_oversized_log_line_retains_its_final_diagnostic(tmp_path, ending):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    log = oracle / "commands" / "commands-0.err"
    diagnostic = "ERROR: final failure"
    log.write_text("x" * (KEEP + 1) + diagnostic + ending, encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    kept = log.read_text(encoding="utf-8")
    assert len(kept) <= KEEP + 200
    assert kept.endswith(diagnostic + ending)
    assert diagnostic in result.stdout
    assert diagnostic in summary


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_a_passing_grade_is_silent_but_its_log_is_still_capped(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=True, commands=[_failed(rc=0)])
    (oracle / "commands").mkdir()
    log = oracle / "commands" / "commands-0.err"
    log.write_text(_numbered(60_000), encoding="utf-8")
    result, summary, _ = _run(tmp_path)
    assert result.stdout == ""
    assert summary == ""
    assert log.stat().st_size <= KEEP + 200  # the artifact is capped whatever the verdict


@pytest.mark.parametrize("grade_text", [None, "invalid JSON"], ids=["absent", "invalid"])
def test_uploaded_logs_are_capped_even_if_the_grade_is_unavailable(tmp_path, grade_text):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = check / "build__oracle"
    (oracle / "commands").mkdir(parents=True)
    if grade_text is not None:
        (oracle / "grade.json").write_text(grade_text, encoding="utf-8")
    logs = (oracle / "oracle.log", oracle / "commands" / "commands-0.out")
    for log in logs:
        log.write_text(_numbered(60_000, "FINAL LINE"), encoding="utf-8")

    _run(tmp_path)

    for log in logs:
        assert log.stat().st_size <= KEEP + 200
        assert log.read_bytes().endswith(b"FINAL LINE\n")


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_a_failing_grade_without_commands_shows_its_non_empty_stderr_files(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    null = _grade(check, "viz__null", passed=False)
    (null / "grade.err").write_text("Traceback: the grader broke\n", encoding="utf-8")
    (null / "grade.log").write_text("", encoding="utf-8")
    result, summary, _ = _run(tmp_path)
    assert "::group::viz__null: grade.err (stderr, last 1 lines)" in result.stdout
    assert "Traceback: the grader broke" in result.stdout
    assert "grade.log" not in result.stdout  # an empty file has nothing to show
    assert "`viz__null` failed at `grade.err`: Traceback: the grader broke" in summary


@pytest.mark.parametrize(
    ("grader", "run"),
    [
        ("custom", "completed"),
        ("custom", {"commands": [_failed()]}),
        ("dokimi:command", {"commands": "completed"}),
        ("dokimi:command", {"commands": ["build-release"]}),
    ],
    ids=["custom-score", "custom-command-data", "non-list-group", "non-object-entry"],
)
def test_non_command_records_fall_back_to_grade_stderr(tmp_path, grader, run):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=None)
    grade_path = oracle / "grade.json"
    grade = json.loads(grade_path.read_text(encoding="utf-8"))
    grade.update(grader=grader, details={"run": run}, metrics={"score": 0.5})
    grade_path.write_text(json.dumps(grade), encoding="utf-8")
    (oracle / "grade.err").write_text("ERROR: custom grader details\n", encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    assert "::group::build__oracle: grade.err" in result.stdout
    assert "ERROR: custom grader details" in result.stdout
    assert "ERROR: custom grader details" in summary


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_the_stdout_is_shown_when_the_command_wrote_no_stderr(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    (oracle / "commands" / "commands-0.out").write_text("FAILED: Build did NOT complete\n", encoding="utf-8")
    result, _, _ = _run(tmp_path)
    assert "(stdout, last 1 lines)" in result.stdout
    assert "FAILED: Build did NOT complete" in result.stdout


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_command_output_cannot_issue_a_workflow_command(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    hostile = "::error title=injected::from the build"
    (oracle / "commands" / "commands-0.err").write_text(hostile + "\n", encoding="utf-8")
    result, _, _ = _run(tmp_path)
    token = re.search(r"::stop-commands::([0-9a-f]+)", result.stdout)
    assert token, result.stdout
    start = result.stdout.index(f"::stop-commands::{token.group(1)}")
    end = result.stdout.index(f"::{token.group(1)}::")
    assert start < result.stdout.index(hostile) < end


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_no_check_directory_is_silent(tmp_path):
    result, summary, _ = _run(tmp_path)
    assert result.stdout == "" and summary == ""


def test_the_command_logs_are_uploaded_and_the_step_runs_before_the_upload():
    steps = _steps()
    names = [s.get("name") for s in steps]
    step = next(s for s in steps if s.get("name") == "Command output")
    upload = next(s for s in steps if s.get("name") == "Upload the check results")
    assert names.index("Command output") < names.index("Upload the check results")
    assert step["if"] == upload["if"] == "${{ always() }}"
    paths = str(upload["with"]["path"]).splitlines()
    assert "${{ runner.temp }}/repo-check/check/*/commands/*.out" in [p.strip() for p in paths]
    assert "${{ runner.temp }}/repo-check/check/*/commands/*.err" in [p.strip() for p in paths]


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_a_command_name_cannot_start_a_line_that_is_a_workflow_command(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    name = "build-release\n::error title=injected::from the name"
    oracle = _grade(check, "build__oracle", passed=False, commands=[{**_failed(), "name": name}])
    (oracle / "commands").mkdir()
    (oracle / "commands" / "commands-0.err").write_text("ERROR: broke\n", encoding="utf-8")
    result, summary, _ = _run(tmp_path)
    assert not any(line.startswith("::error") for line in result.stdout.splitlines())
    assert "\n::error" not in summary
