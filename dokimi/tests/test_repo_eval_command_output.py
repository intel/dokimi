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


def _check_report(check: Path, problems: list[str], **stages: Any) -> None:
    record = {"task": "build", "verdict": "broken" if problems else "ok", "problems": problems, **stages}
    (check / "check.json").write_text(json.dumps({"tasks": [record]}), encoding="utf-8")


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
    diagnostic = "src/parser.c:42: ERROR: missing header"
    (oracle / "commands" / "commands-0.err").write_text(_numbered(300, diagnostic), encoding="utf-8")
    (oracle / "commands" / "commands-0.out").write_text("stdout line\n", encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    assert "::group::build__oracle: build-release (stderr, last 50 lines)" in result.stdout
    assert "ERROR: missing header" in result.stdout
    assert "line 251\n" in result.stdout and "line 249\n" not in result.stdout  # the last 50 lines, no more
    assert "::endgroup::" in result.stdout
    assert f"`build__oracle` failed at `build-release`: {diagnostic}" in summary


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
    assert re.fullmatch(rb"line \d+", kept.split(b"\n")[1])  # the kept tail starts at a whole line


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


def test_a_long_line_before_a_short_last_line_keeps_its_diagnostic(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    log = oracle / "commands" / "commands-0.err"
    diagnostic = "src/a.c:1: ERROR: the real failure"
    log.write_text("\r".join(["progress"] * 40_000) + f"\r{diagnostic}\nbuild stopped\n", encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    kept = log.read_text(encoding="utf-8")
    assert KEEP - 4096 <= len(kept) <= KEEP + 200
    assert diagnostic in kept
    assert diagnostic in result.stdout
    assert f"`build__oracle` failed at `build-release`: {diagnostic}" in summary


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


def test_a_read_only_oversized_log_does_not_stop_the_check(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=True)
    oversized = "x" * (3 * KEEP) + "ERROR: final failure\n"
    extra, other = oracle / "extra.log", oracle / "other.log"
    extra.write_text(oversized, encoding="utf-8")
    other.write_text(oversized, encoding="utf-8")
    extra.chmod(0o444)
    if os.access(extra, os.W_OK):
        pytest.skip("this user can write to read-only files")

    result, summary, _ = _run(tmp_path)

    assert "extra.log" in result.stdout
    assert summary == ""
    assert extra.read_text(encoding="utf-8") == oversized
    assert other.stat().st_size < KEEP + 200


def test_an_inaccessible_check_directory_does_not_stop_other_checks(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    blocked = _grade(check, "aaaa__oracle", passed=False)
    oracle = _grade(check, "build__oracle", passed=False)
    (oracle / "grade.err").write_text("ERROR: usable grade log\n", encoding="utf-8")
    blocked.chmod(0o000)
    try:
        if os.access(blocked, os.X_OK):
            pytest.skip("this user can bypass directory permissions")

        result, summary, _ = _run(tmp_path)

        assert "aaaa__oracle" in result.stdout
        assert "ERROR: usable grade log" in result.stdout and "ERROR: usable grade log" in summary
    finally:
        blocked.chmod(0o700)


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


def test_the_actual_strict_gate_failure_shows_the_failed_regression(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=True, commands=[_failed(rc=0)])
    grade_path = oracle / "grade.json"
    grade = json.loads(grade_path.read_text(encoding="utf-8"))
    grade["metrics"]["strict_pass"] = False
    grade["details"]["run"]["regression"] = [{**_failed(), "name": "run-regression"}]
    grade_path.write_text(json.dumps(grade), encoding="utf-8")
    (oracle / "commands").mkdir()
    (oracle / "commands" / "regression-0.err").write_text("ERROR: regression failed\n", encoding="utf-8")
    _check_report(
        check, ["oracle: the reference solution does not pass the gate"],
        oracle={"status": "graded", "success": False, "score": None, "score_only": False, "pass": True},
    )

    result, summary, _ = _run(tmp_path)

    assert "::group::build__oracle: run-regression" in result.stdout
    assert "`build__oracle` failed at `run-regression`: ERROR: regression failed" in summary


@pytest.mark.parametrize(
    ("kind", "passed", "success", "score"),
    [("null", False, False, None), ("null", None, None, 0.5), ("oracle", None, None, 1.0),
     ("oracle", False, True, None)],
    ids=["expected-null-failure", "null-below-max", "oracle-at-max", "oracle-alternate-gate"],
)
def test_successful_check_steps_are_silent_using_the_recorded_verdict(tmp_path, kind, passed, success, score):
    check = tmp_path / "runner" / "repo-check" / "check"
    grade_dir = _grade(check, f"build__{kind}", passed=passed)
    (grade_dir / "grade.err").write_text("unneeded grading noise\n", encoding="utf-8")
    outcome = {"status": "graded", "success": success, "score": score, "score_only": passed is None, "pass": passed}
    _check_report(check, [], **{kind: outcome})

    result, summary, _ = _run(tmp_path)

    assert result.stdout == "" and summary == ""


def test_a_null_grade_reaching_score_max_shows_its_diagnostics(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    null = _grade(check, "build__null", passed=None)
    (null / "grade.err").write_text("ERROR: unexpected null score\n", encoding="utf-8")
    _check_report(
        check, ["null: the untouched workspace reaches score.max 1.0"],
        null={"status": "graded", "success": None, "score": 1.0, "score_only": True, "pass": None},
    )

    result, summary, _ = _run(tmp_path)

    assert "ERROR: unexpected null score" in result.stdout
    assert "ERROR: unexpected null score" in summary


@pytest.mark.parametrize(
    ("stage", "problem", "log"),
    [
        ("oracle", "oracle exited 3; see /check/build__oracle/oracle.log", "oracle.err"),
        ("oracle", "oracle timed out; see /check/build__oracle/oracle.log", "oracle.err"),
        ("null", "null: grader failure (grade exited 2); see /check/build__null/grade.log", "grade.err"),
    ],
    ids=["oracle-exited", "oracle-timed-out", "null-grader-failure"],
)
def test_a_stage_that_could_not_run_shows_its_stderr(tmp_path, stage, problem, log):
    check = tmp_path / "runner" / "repo-check" / "check"
    grade_dir = check / f"build__{stage}"
    grade_dir.mkdir(parents=True)
    (grade_dir / log).write_text("ERROR: the stage could not run\n", encoding="utf-8")
    _check_report(check, [problem])

    result, summary, _ = _run(tmp_path)

    assert f"::group::build__{stage}: {log} (stderr, last 1 lines)" in result.stdout
    assert f"`build__{stage}` failed at `{log}`: ERROR: the stage could not run" in summary


@pytest.mark.parametrize("null_problem", [False, True], ids=["flaky-only", "also-broken"])
def test_the_repeated_oracle_shows_diagnostics_when_its_verdict_differs(tmp_path, null_problem):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=True)
    repeat = _grade(check, "build__oracle2", passed=False)
    (oracle / "test.err").write_text("harmless warning\n", encoding="utf-8")
    (repeat / "test.err").write_text("ERROR: repeat failed\n", encoding="utf-8")
    flake = "the two oracle runs differ: graded, pass True then graded, pass False"
    problems = ["null: the untouched workspace passes the gate"] if null_problem else [f"flaky: {flake}"]
    _check_report(
        check, problems, verdict="broken" if null_problem else "flaky", flaky=[flake],
        oracle={"status": "graded", "success": True, "pass": True},
        oracle_again={"status": "graded", "success": False, "pass": False},
    )

    result, summary, _ = _run(tmp_path)

    assert "harmless warning" not in result.stdout
    assert "ERROR: repeat failed" in result.stdout
    assert "`build__oracle2` failed at `test.err`: ERROR: repeat failed" in summary


@pytest.mark.outcome("cjm-repo-eval-workflow")
def test_the_stdout_is_shown_when_the_command_wrote_no_stderr(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    (oracle / "commands" / "commands-0.out").write_text("FAILED: Build did NOT complete\n", encoding="utf-8")
    result, _, _ = _run(tmp_path)
    assert "(stdout, last 1 lines)" in result.stdout
    assert "FAILED: Build did NOT complete" in result.stdout


def test_the_command_shows_both_streams_and_summarizes_the_failure_once(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    (oracle / "commands" / "commands-0.err").write_text("warning: incomplete build\n", encoding="utf-8")
    (oracle / "commands" / "commands-0.out").write_text(_numbered(300, "FAILED: missing target"), encoding="utf-8")

    result, summary, _ = _run(tmp_path)

    assert "warning: incomplete build" in result.stdout
    assert "FAILED: missing target" in result.stdout
    assert "(stderr, last 1 lines)" in result.stdout
    assert "(stdout, last 50 lines)" in result.stdout
    assert "line 251\n" in result.stdout and "line 250\n" not in result.stdout
    assert summary.count("`build__oracle` failed at `build-release`:") == 1
    assert "FAILED: missing target" in summary


def test_an_unreadable_stream_leaves_a_bounded_tail_from_the_other_stream(tmp_path):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    err, out = oracle / "commands" / "commands-0.err", oracle / "commands" / "commands-0.out"
    err.write_text("cannot read this\n", encoding="utf-8")
    out.write_text("should not appear " + "x" * (3 * KEEP) + "FAILED: final failure\n", encoding="utf-8")
    err.chmod(0o000)
    out.chmod(0o444)
    if os.access(err, os.R_OK) or os.access(out, os.W_OK):
        pytest.skip("this user can bypass file permissions")

    result, summary, _ = _run(tmp_path)

    assert "commands-0.err" in result.stdout
    assert "cannot read this" not in result.stdout and "should not appear" not in result.stdout
    assert len(result.stdout) < KEEP + 1024
    assert "FAILED: final failure" in result.stdout and "FAILED: final failure" in summary


@pytest.mark.outcome("cjm-repo-eval-workflow")
@pytest.mark.parametrize("suffix", ["err", "out"])
def test_command_output_cannot_issue_a_workflow_command(tmp_path, suffix):
    check = tmp_path / "runner" / "repo-check" / "check"
    oracle = _grade(check, "build__oracle", passed=False, commands=[_failed()])
    (oracle / "commands").mkdir()
    hostile = "::error title=injected::from the build"
    (oracle / "commands" / f"commands-0.{suffix}").write_text(hostile + "\n", encoding="utf-8")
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
