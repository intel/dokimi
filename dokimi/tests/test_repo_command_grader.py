# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:command``: the task's argv commands, run in the grading container, decide the grade."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi.repos.container import ContainerError
from dokimi.repos.graders import command, main
from dokimi.repos.grading import EvalContext, _apply_reference, _run_commands
from dokimi.repos.manifest import parse_manifest
from dokimi.repos.workspace import Task
from repo_eval_fixture import FakeRunner, write

PY = sys.executable
MANIFEST = {"schema": "repo_manifest.v1", "id": "toy", "source": {"url": "https://example.invalid/toy"},
            "eval_dir": ".agent-eval", "guidance": {"globs": ["**/AGENTS.md"]},
            "image": {"dockerfile": ".agent-eval/Dockerfile", "network": "none",
                      "env": {"EVAL_BAZEL_OUTPUT_BASE": "{run_dir}/ob"}},
            "tasks": ".agent-eval/tasks", "entry_points": {"grade": "python3 {eval_dir}/run.py grade"}}


def _entry(rc: int = 0, timed_out: bool = False, name: str = "cmd") -> dict:
    return {"name": name, "argv": ["true"], "rc": rc, "timed_out": timed_out, "wall_s": 0.1, "log": "x"}


def _run_dir(tmp_path: Path, record: dict | None = None, **task) -> Path:
    """A run directory with the task's ``task.json`` and, unless None, the framework's ``commands.json``."""
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    (rd / "task.json").write_text(json.dumps({"id": "t", "grader": "dokimi:command",
                                              "commands": [{"argv": ["true"]}], **task}))
    if record is None:
        record = {"problem": None, "commands": [_entry()], "regression": [], "cleanup": []}
    if record is not False:
        (rd / command.RECORD).write_text(json.dumps(record))
    return rd


def _grade(tmp_path: Path, rd: Path) -> dict:
    return main.grade("command", tmp_path, rd)


def test_the_builtin_is_registered_under_its_name():
    from dokimi.repos.graders import NAMES, TASK_PROBLEMS
    assert "command" in NAMES and "command" in main.GRADERS and "command" in main.VERSIONS
    assert TASK_PROBLEMS["command"] is command.task_problems


def test_passing_commands_pass_and_report_their_metrics(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path))
    assert doc["pass"] is True and doc["errors"] == []
    assert doc["metrics"] == {"commands_pass": True, "regress_pass": None, "strict_pass": True,
                              "artifact_ok": None, "root_cause_fixed": None, "n_commands": 1, "n_timed_out": 0}


def test_a_failing_regression_fails_strict_pass_only(tmp_path):
    rec = {"problem": None, "commands": [_entry()], "regression": [_entry(rc=1)], "cleanup": []}
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, regression=[{"argv": ["true"]}]))
    assert (doc["pass"], doc["metrics"]["regress_pass"], doc["metrics"]["strict_pass"]) == (True, False, False)


def test_a_failing_command_fails_pass_and_the_regression_is_still_reported(tmp_path):
    rec = {"problem": None, "commands": [_entry(rc=1)], "regression": [_entry()], "cleanup": []}
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, regression=[{"argv": ["true"]}]))
    assert doc["pass"] is False and doc["metrics"]["commands_pass"] is False
    assert doc["metrics"]["regress_pass"] is True and doc["metrics"]["strict_pass"] is False


def test_every_command_must_pass_and_a_timeout_is_a_failure(tmp_path):
    rec = {"problem": None, "commands": [_entry(), _entry(rc=None, timed_out=True)], "regression": [], "cleanup": []}
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, commands=[{"argv": ["a"]}, {"argv": ["b"]}]))
    assert doc["pass"] is False and doc["metrics"]["n_timed_out"] == 1 and doc["metrics"]["n_commands"] == 2


def test_cleanup_does_not_grade(tmp_path):
    rec = {"problem": None, "commands": [_entry()], "regression": [], "cleanup": [_entry(rc=3)]}
    assert _grade(tmp_path, _run_dir(tmp_path, rec, cleanup=[{"argv": ["x"]}]))["pass"] is True


def test_a_missing_record_or_a_staging_problem_is_not_graded(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path / "a", record=False))
    assert doc["pass"] is None and doc["errors"][0].startswith("ValueError: no commands.json")
    doc = _grade(tmp_path, _run_dir(tmp_path / "b", {"problem": "hidden file x: a link"}))
    assert doc["pass"] is None and doc["errors"][0] == "ValueError: hidden file x: a link"


def test_an_artifact_glob_must_match_a_regular_file_inside_the_run(tmp_path):
    rd = _run_dir(tmp_path, artifact="bazel-bin/release/**/libonedal_core.so*")
    assert _grade(tmp_path, rd)["metrics"]["artifact_ok"] is False
    assert _grade(tmp_path, rd)["pass"] is False
    lib = rd / "workspace/bazel-bin/release/lnx/lib/libonedal_core.so.3"
    lib.parent.mkdir(parents=True)
    lib.write_bytes(b"\x7fELF")
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["artifact_ok"] is True and doc["pass"] is True
    assert doc["details"]["artifact"] == "bazel-bin/release/lnx/lib/libonedal_core.so.3"


def test_an_artifact_link_out_of_the_run_does_not_count(tmp_path):
    outside = tmp_path / "outside.so"
    outside.write_bytes(b"\x7fELF")
    rd = _run_dir(tmp_path, artifact="out/*.so")
    (rd / "workspace/out").mkdir()
    (rd / "workspace/out/a.so").symlink_to(outside)
    assert _grade(tmp_path, rd)["metrics"]["artifact_ok"] is False


def test_root_cause_checks_the_file_content_and_is_not_gating(tmp_path):
    rd = _run_dir(tmp_path, root_cause={"file": "src/a.hpp", "must_not_contain": "i < 32"})
    write(rd / "workspace", "src/a.hpp", "for (i = 0; i < 64; i++)\n")
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["root_cause_fixed"] is True and doc["pass"] is True
    write(rd / "workspace", "src/a.hpp", "for (i = 0; i < 32; i++)\n")
    assert _grade(tmp_path, rd)["metrics"]["root_cause_fixed"] is False
    (rd / "workspace/src/a.hpp").unlink()
    assert _grade(tmp_path, rd)["metrics"]["root_cause_fixed"] is False


@pytest.mark.parametrize(("raw", "problem"), [
    ({}, "commands must be a non-empty list"),
    ({"commands": []}, "commands must be a non-empty list"),
    ({"commands": [{"argv": []}]}, "commands[0].argv must be a non-empty list of strings"),
    ({"commands": [{"argv": ["bazel", 3]}]}, "commands[0].argv must be a non-empty list of strings"),
    ({"commands": [{"argv": ["bazel"], "shell": "x"}]}, "commands[0] has unknown keys: shell"),
    ({"commands": [{"argv": ["x"]}], "regression": []}, "regression must be a non-empty list"),
    ({"commands": [{"argv": ["x"]}], "artifact": "/abs/*.so"}, "artifact must be a workspace-relative glob"),
    ({"commands": [{"argv": ["x"]}], "artifact": "../*.so"}, "artifact must be a workspace-relative glob"),
    ({"commands": [{"argv": ["x"]}], "root_cause": {"file": "a"}},
     "root_cause needs must_contain or must_not_contain"),
    ({"commands": [{"argv": ["x"]}], "hidden_files": ["../a"]}, "hidden_files must be a list"),
    ({"commands": [{"argv": ["x"]}], "oracle_patch": "../p"}, "oracle_patch must be a task-relative file path"),
])
def test_task_problems(raw, problem):
    assert any(p.startswith(problem) for p in command.task_problems(raw)), command.task_problems(raw)


def test_a_valid_task_has_no_problem():
    raw = {"commands": [{"argv": ["bazel", "test", "//a:b"], "name": "t"}], "regression": [{"argv": ["x"]}],
           "cleanup": [{"argv": ["bazel", "shutdown"]}], "hidden_files": ["a/test.cpp"], "artifact": "bazel-bin/*",
           "root_cause": {"file": "a/b.hpp", "must_contain": "x"}, "oracle_patch": "oracle.patch"}
    assert command.task_problems(raw) == []


def _repo_with_patch(ws: Path, task_dir: Path, before: str, after: str) -> None:
    """A git work tree at ``ws`` holding ``before``, and an ``oracle.patch`` in the task that turns it into ``after``."""
    ws.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "f.txt").write_text(before)
    subprocess.run(["git", "-C", str(ws), "add", "f.txt"], check=True)
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b"],
                   check=True)
    (ws / "f.txt").write_text(after)
    patch = subprocess.run(["git", "-C", str(ws), "diff"], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "-C", str(ws), "checkout", "-q", "--", "f.txt"], check=True)
    write(task_dir, "oracle.patch", patch)


def _oracle_task(tmp_path: Path, **raw) -> Task:
    return Task(id="t", raw={"id": "t", "grader": "dokimi:command", "commands": [{"argv": ["x"]}], **raw},
                dir=tmp_path / "task")


def test_the_host_applies_the_reference_patch_before_the_oracle(tmp_path):
    rd = tmp_path / "rd"
    _repo_with_patch(rd / "workspace", tmp_path / "task", "a\n", "fixed\n")
    task = _oracle_task(tmp_path, oracle_patch="oracle.patch")
    _apply_reference(task, rd)
    assert (rd / "workspace/f.txt").read_text() == "fixed\n"
    assert command.oracle(task.raw, task.dir, rd) == ""


def test_the_host_reverses_setup_patches_without_an_oracle_patch(tmp_path):
    rd = tmp_path / "rd"
    _repo_with_patch(rd / "workspace", tmp_path / "task", "a\n", "fixed\n")
    (rd / "workspace/f.txt").write_text("fixed\n")  # the setup patch was applied: the reference reverses it
    task = _oracle_task(tmp_path, setup_patch="oracle.patch")
    _apply_reference(task, rd)
    assert (rd / "workspace/f.txt").read_text() == "a\n"


def test_a_reference_patch_that_does_not_apply_stops_the_oracle(tmp_path):
    rd = tmp_path / "rd"
    _repo_with_patch(rd / "workspace", tmp_path / "task", "a\n", "fixed\n")
    (rd / "workspace/f.txt").write_text("other\n")
    with pytest.raises(ContainerError, match="oracle.patch does not apply"):
        _apply_reference(_oracle_task(tmp_path, oracle_patch="oracle.patch"), rd)


def test_the_container_oracle_checks_the_patch_files_and_answers_empty(tmp_path):
    write(tmp_path / "task", "oracle.patch", "")
    assert command.oracle({"commands": [{"argv": ["x"]}], "oracle_patch": "oracle.patch"}, tmp_path / "task") == ""
    with pytest.raises(ValueError, match="reference patch gone.patch is not in the task"):
        command.oracle({"commands": [{"argv": ["x"]}], "oracle_patch": "gone.patch"}, tmp_path / "task")


def _hidden_task(tmp_path: Path, **raw) -> Task:
    td = tmp_path / "content/t"
    write(td, "hidden/tests/test_a.py", "def test_a():\n    pass\n")
    base = {"id": "t", "family": "fix", "base": "a" * 40, "prompt": "p", "grader": "dokimi:command",
            "commands": [{"name": "run", "argv": [PY, "-c", "import sys; sys.exit(0)"]}]}
    return Task(id="t", raw={**base, **raw}, dir=td)


def _ctx(tmp_path: Path, runner: FakeRunner) -> EvalContext:
    return EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=tmp_path / "content",
                       image="img", runner=runner)


def test_the_framework_runs_each_group_in_order_and_records_the_exits(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], regression=[
        {"name": "reg", "argv": [PY, "-c", "import sys; sys.exit(0)"]}],
        cleanup=[{"argv": [PY, "-c", "pass"]}], commands=[{"name": "run", "argv": [PY, "-c", "import sys; sys.exit(4)"]}])
    rd, runner = tmp_path / "rd", FakeRunner()
    (rd / "workspace").mkdir(parents=True)
    _run_commands(_ctx(tmp_path, runner), task, rd, "none", [], None)
    record = json.loads((rd / command.RECORD).read_text())
    assert record["problem"] is None
    assert [e["rc"] for e in record["commands"]] == [4]
    assert [e["rc"] for e in record["regression"]] == [0]
    assert [e["rc"] for e in record["cleanup"]] == [0]
    assert (rd / "workspace/tests/test_a.py").is_file()  # the hidden file is staged for the grade
    assert len(runner.specs) == 3 and runner.specs[0].argv[-1] == "import sys; sys.exit(4)"
    (rd / "task.json").write_text(json.dumps(task.raw))
    doc = main.grade("command", tmp_path, rd)  # the in-container grader reads what the host recorded
    assert doc["pass"] is False and doc["metrics"]["regress_pass"] is True


def test_a_staging_problem_runs_no_command(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"])
    rd, runner = tmp_path / "rd", FakeRunner()
    (rd / "workspace/tests/test_a.py").mkdir(parents=True)  # a directory where the hidden file goes
    _run_commands(_ctx(tmp_path, runner), task, rd, "none", [], None)
    assert json.loads((rd / command.RECORD).read_text())["problem"].startswith("hidden file tests/test_a.py")
    assert runner.specs == []


def test_the_image_script_grades_a_command_run_under_dash_i(tmp_path):
    """``python3 -I main.py grade command`` is how the grading container runs it: no package import path."""
    rd = _run_dir(tmp_path, {"problem": None, "commands": [_entry(rc=2)], "regression": [], "cleanup": []})
    done = subprocess.run([PY, "-I", "-B", str(Path(main.__file__)), "grade", "command", str(tmp_path), str(rd)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads((rd / "grade.json").read_text())["pass"] is False
