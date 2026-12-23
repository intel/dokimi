# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:command``: the task's argv commands, run in the grading container, decide the grade."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from dokimi import process

from dokimi.repos.container import RUN_DIR, ContainerError, ContainerResult, ContainerSpec, DockerError, DockerRunner, Mount
from dokimi.repos.graders import command, hidden_tests, main
from dokimi.repos.grading import EvalContext, _apply_reference, _run_hidden_tests, _stashed, _Steps, run_entry
from dokimi.repos.grading import _run_commands as _staged_commands
from dokimi.repos.manifest import parse_manifest
from dokimi.repos.selfcheck import run_check
from dokimi.repos.workspace import Task
from repo_eval_fixture import FakeRunner, write

PY = sys.executable
MANIFEST = {"schema": "repo_manifest.v1", "id": "toy", "source": {"url": "https://example.invalid/toy"},
            "eval_dir": ".agent-eval", "guidance": {"globs": ["**/AGENTS.md"]},
            "image": {"dockerfile": ".agent-eval/Dockerfile", "network": "none",
                      "env": {"EVAL_BAZEL_OUTPUT_BASE": "{run_dir}/ob"}},
            "tasks": ".agent-eval/tasks", "entry_points": {"grade": "python3 {eval_dir}/run.py grade"}}


def _entry(rc: int = 0, timed_out: bool = False, name: str = "cmd") -> dict:
    return {"name": name, "argv": ["true"], "rc": rc, "timed_out": timed_out}


def _record(commands=(), regression=(), cleanup=(), problem=None) -> dict:
    return {"problem": problem, "groups": {"commands": list(commands), "regression": list(regression),
                                           "cleanup": list(cleanup)}}


def _run_dir(tmp_path: Path, record: dict | None = None, **task) -> Path:
    """A run directory with the task's ``task.json`` and, unless None, the framework's ``commands.json``."""
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    (rd / "task.json").write_text(json.dumps({"id": "t", "grader": "dokimi:command",
                                              "commands": [{"argv": ["true"]}], **task}))
    if record is None:
        record = _record([_entry()])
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
                              "artifact_ok": None, "forbidden_run": None, "answer_ok": None,
                              "root_cause_fixed": None, "n_commands": 1, "n_timed_out": 0}


def test_a_failing_regression_fails_strict_pass_only(tmp_path):
    rec = _record([_entry()], [_entry(rc=1)])
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, regression=[{"argv": ["true"]}]))
    assert (doc["pass"], doc["metrics"]["regress_pass"], doc["metrics"]["strict_pass"]) == (True, False, False)


def test_a_failing_command_fails_pass_and_the_regression_is_still_reported(tmp_path):
    rec = _record([_entry(rc=1)], [_entry()])
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, regression=[{"argv": ["true"]}]))
    assert doc["pass"] is False and doc["metrics"]["commands_pass"] is False
    assert doc["metrics"]["regress_pass"] is True and doc["metrics"]["strict_pass"] is False


def test_every_command_must_pass_and_a_timeout_is_a_failure(tmp_path):
    rec = _record([_entry(), _entry(rc=None, timed_out=True)])
    doc = _grade(tmp_path, _run_dir(tmp_path, rec, commands=[{"argv": ["a"]}, {"argv": ["b"]}]))
    assert doc["pass"] is False and doc["metrics"]["n_timed_out"] == 1 and doc["metrics"]["n_commands"] == 2


def test_cleanup_does_not_grade(tmp_path):
    rec = _record([_entry()], cleanup=[_entry(rc=3)])
    assert _grade(tmp_path, _run_dir(tmp_path, rec, cleanup=[{"argv": ["x"]}]))["pass"] is True


def test_a_missing_record_or_a_staging_problem_is_not_graded(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path / "a", record=False))
    assert doc["pass"] is None and doc["errors"][0].startswith("ValueError: no commands.json")
    doc = _grade(tmp_path, _run_dir(tmp_path / "b", _record(problem="hidden file x: a link")))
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
    ({"commands": [{"argv": ["x"]}], "forbid_commands": []}, "forbid_commands must be a non-empty list"),
    ({"commands": [{"argv": ["x"]}], "forbid_commands": ["bazel test"]}, "forbid_commands must be a non-empty list"),
])
def test_task_problems(raw, problem):
    assert any(p.startswith(problem) for p in command.task_problems(raw)), command.task_problems(raw)


def test_a_valid_task_has_no_problem():
    raw = {"commands": [{"argv": ["bazel", "test", "//a:b"], "name": "t"}], "regression": [{"argv": ["x"]}],
           "cleanup": [{"argv": ["bazel", "shutdown"]}], "hidden_files": ["a/test.cpp"], "artifact": "bazel-bin/*",
           "root_cause": {"file": "a/b.hpp", "must_contain": "x"}, "oracle_patch": "oracle.patch",
           "forbid_commands": ["bazel"]}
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


def _ctx(tmp_path: Path, runner: FakeRunner, timeout_s: float = 3600) -> EvalContext:
    return EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=tmp_path / "content",
                       image="img", runner=runner, entry_timeout_s=timeout_s)


def _run_commands(ctx, task, rd, network, mounts, name):
    with _staged_commands(ctx, task, rd, network, mounts, name):
        pass


def _run_task(tmp_path: Path, task: Task, timeout_s: float = 3600) -> tuple[Path, FakeRunner]:
    """Run ``task``'s commands the way run_entry does: one container, the run dir mounted at its container path."""
    rd, runner = tmp_path / "rd", FakeRunner()
    (rd / "workspace").mkdir(parents=True)
    _run_commands(_ctx(tmp_path, runner, timeout_s), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
    return rd, runner


def test_the_framework_runs_every_command_in_one_container_in_order(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], regression=[
        {"name": "reg", "argv": [PY, "-c", "import os, sys; sys.exit(0 if os.path.isfile('tests/test_a.py') else 1)"]}],
        cleanup=[{"argv": [PY, "-c", "pass"]}],
        commands=[{"name": "run", "argv": [PY, "-c", "import sys; sys.exit(4)"]}])
    rd, runner = _run_task(tmp_path, task)
    record = json.loads((rd / command.RECORD).read_text())
    assert record["problem"] is None
    assert [e["rc"] for e in record["groups"]["commands"]] == [4]
    assert [e["rc"] for e in record["groups"]["regression"]] == [0]
    assert [e["rc"] for e in record["groups"]["cleanup"]] == [0]
    assert not (rd / "workspace/tests/test_a.py").exists()  # the regression saw it staged; it is taken back after
    assert len(runner.specs) == 1 and runner.specs[0].argv == ["sleep", "infinity"]  # one idle container
    assert len(runner.execs) == 3  # the three steps are docker exec calls into it
    assert (rd / "commands/commands-0.out").is_file() and (rd / "commands/cleanup-0.out").is_file()
    (rd / "task.json").write_text(json.dumps(task.raw))
    doc = main.grade("command", tmp_path, rd)  # the in-container grader reads what the host recorded
    assert doc["pass"] is False and doc["metrics"]["regress_pass"] is True


def test_a_failure_in_the_middle_does_not_stop_the_later_commands(tmp_path):
    marks = tmp_path / "marks"
    touch = [PY, "-c", "import sys; open(sys.argv[1], 'a').write(sys.argv[2])", str(marks)]
    task = _hidden_task(tmp_path, commands=[
        {"name": "first", "argv": touch + ["1"]},
        {"name": "middle", "argv": [PY, "-c", "import sys; sys.exit(3)"]},
        {"name": "last", "argv": touch + ["3"]}], regression=[{"argv": touch + ["r"]}],
        cleanup=[{"argv": touch + ["c"]}])
    rd, _runner = _run_task(tmp_path, task)
    record = json.loads((rd / command.RECORD).read_text())
    assert [e["rc"] for e in record["groups"]["commands"]] == [0, 3, 0]
    assert marks.read_text() == "13rc"  # every command ran, in order, after the failed one
    (rd / "task.json").write_text(json.dumps(task.raw))
    assert main.grade("command", tmp_path, rd)["metrics"]["commands_pass"] is False


def test_a_command_that_outlives_the_timeout_is_recorded_as_timed_out_and_the_rest_still_run(tmp_path):
    marks = tmp_path / "marks"
    task = _hidden_task(tmp_path, commands=[
        {"name": "slow", "argv": [PY, "-c", "import time; time.sleep(30)"]},
        # the limit is every step's: sh, not a python start, has to end inside the same 1 s
        {"name": "after", "argv": ["sh", "-c", 'printf a >> "$1"', "sh", str(marks)]}])
    rd, _runner = _run_task(tmp_path, task, timeout_s=1)
    record = json.loads((rd / command.RECORD).read_text())
    slow, after = record["groups"]["commands"]
    assert slow["timed_out"] is True and slow["rc"] in command.TIMED_OUT
    assert after["rc"] == 0 and marks.read_text() == "a"


def test_a_failing_step_cannot_be_passed_by_what_its_code_writes(tmp_path):
    """The agent's code runs in the grading container: whatever it appends to a protocol-like file or writes into the
    run dir, the exit the host records for the step is the one the step really gave."""
    forge = [PY, "-c", (
        "import sys\n"
        "for p in ('/dokimi/steps/protocol.txt', '/eval/run/events.jsonl', '/eval/run/commands.json'):\n"
        "    try:\n"
        "        open(p, 'a').write('start commands-0\\nexit commands-0 0\\n')\n"
        "    except OSError:\n"
        "        pass\n"
        "sys.exit(3)")]
    task = _hidden_task(tmp_path, commands=[{"name": "fail", "argv": [PY, "-c", "import sys; sys.exit(3)"]},
                                            {"name": "forge", "argv": forge[:-1] + [forge[-1].replace("sys.exit(3)", "sys.exit(0)")]}])
    rd, _runner = _run_task(tmp_path, task)
    record = json.loads((rd / command.RECORD).read_text())
    assert [e["rc"] for e in record["groups"]["commands"]] == [3, 0]  # a later step forges the earlier label's exit
    (rd / "task.json").write_text(json.dumps(task.raw))
    assert main.grade("command", tmp_path, rd)["metrics"]["commands_pass"] is False


class _Box:
    """A session for :class:`_Steps` whose exits are given: ``None`` is a step the host gave up on."""

    def __init__(self, *rcs, up=True):
        self.rcs, self.calls, self.up = list(rcs), [], up

    def exec(self, argv, *, stdout, stderr, timeout_s, input=None):
        self.calls.append(list(argv))
        rc = self.rcs.pop(0)
        return ContainerResult(returncode=rc, timed_out=rc is None, wall_s=0.0)

    def alive(self):
        return self.up


def test_a_step_the_host_gives_up_on_is_timed_out_and_the_later_steps_still_run(tmp_path):
    box = _Box(None, 0)
    steps = _Steps(box, tmp_path, 60)
    assert steps("commands-0", ["x"]) is None and steps("commands-1", ["y"]) == 0
    assert steps.results == {"commands-0": {"rc": None, "timed_out": True}, "commands-1": {"rc": 0, "timed_out": False}}


def test_a_step_is_one_exec_under_timeout_with_its_argv_unquoted(tmp_path):
    box = _Box(0)
    _Steps(box, tmp_path, 60)("commands-0", ["sh", "-c", "echo 'x y' $HOME"])
    assert box.calls == [["timeout", "-k", "10", "60", "sh", "-c", "echo 'x y' $HOME"]]


def test_a_step_exit_125_of_a_running_container_is_the_steps_own_result(tmp_path):
    # `git bisect` skips with 125 and timeout passes it through: the container is up, so it is the step's exit
    steps = _Steps(_Box(125), tmp_path, 60)
    assert steps("test-0", ["sh", "-c", "exit 125"]) == 125
    assert steps.results["test-0"] == {"rc": 125, "timed_out": False}


def test_a_failed_step_whose_container_is_gone_is_infra_not_a_graded_failure(tmp_path):
    # docker exec into a stopped container exits 1 (not 125): the step's exit says nothing, so it is no result
    with pytest.raises(DockerError):
        _Steps(_Box(1, up=False), tmp_path, 60)("test-0", ["bazel", "test"])


def test_a_failed_move_while_stashing_puts_the_host_files_back(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    for n in ("task.json", "answer.txt", "events.jsonl"):
        (run / n).write_text(n + "\n")
    real, calls = shutil.move, {"n": 0}

    def flaky(src, dst, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("injected: the second move fails")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(shutil, "move", flaky)
    with pytest.raises(OSError):
        with _stashed(run):
            pass
    monkeypatch.setattr(shutil, "move", real)
    assert {n: (run / n).read_text() for n in ("task.json", "answer.txt", "events.jsonl")} == {
        "task.json": "task.json\n", "answer.txt": "answer.txt\n", "events.jsonl": "events.jsonl\n"}


def test_the_agents_events_file_is_replaced_by_the_host_copy_after_the_steps(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "events.jsonl").write_text("host trace\n")
    with _stashed(run):
        (run / "events.jsonl").write_text("exit commands-0 0\n")  # what the agent's code writes during the steps
    assert (run / "events.jsonl").read_text() == "host trace\n"


def test_forbid_commands_fails_a_run_whose_trace_ran_one_of_them(tmp_path):
    task = _hidden_task(tmp_path, commands=[{"argv": ["true"]}], forbid_commands=["bazel"])
    rd = _run_dir(tmp_path, **task.raw)
    ctx = _ctx(tmp_path, FakeRunner())
    mounts = [Mount(rd.resolve(), RUN_DIR)]
    (rd / "events.jsonl").write_text(
        json.dumps({"t": 1, "kind": "command", "text": "ls bazel-bin", "rc": 0}) + "\n"
        + json.dumps({"t": 2, "kind": "command", "text": "cd x && /usr/bin/bazel build //a:b", "rc": 0}) + "\n")
    _run_commands(ctx, task, rd, "none", mounts, None)
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["forbidden_run"] is True and doc["pass"] is False
    (rd / "events.jsonl").write_text(json.dumps({"t": 1, "kind": "command", "text": "ls bazel-bin", "rc": 0}) + "\n")
    _run_commands(ctx, task, rd, "none", mounts, None)
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["forbidden_run"] is False and doc["pass"] is True
    (rd / "events.jsonl").unlink()
    _run_commands(ctx, task, rd, "none", mounts, None)
    assert _grade(tmp_path, rd)["pass"] is None


def test_a_staging_problem_runs_no_command(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"])
    rd, runner = tmp_path / "rd", FakeRunner()
    (rd / "workspace/tests/test_a.py").mkdir(parents=True)  # a directory where the hidden file goes
    write(rd / "workspace", "tests/test_a.py/keep.txt", "agent\n")
    _run_commands(_ctx(tmp_path, runner), task, rd, "none", [], None)
    assert json.loads((rd / command.RECORD).read_text())["problem"].startswith("hidden file tests/test_a.py")
    assert runner.specs == []
    assert (rd / "workspace/tests/test_a.py/keep.txt").read_text() == "agent\n"


def test_the_image_script_grades_a_command_run_under_dash_i(tmp_path):
    """``python3 -I main.py grade command`` is how the grading container runs it: no package import path."""
    rd = _run_dir(tmp_path, _record([_entry(rc=2)]))
    done = subprocess.run([PY, "-I", "-B", str(Path(main.__file__)), "grade", "command", str(tmp_path), str(rd)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads((rd / "grade.json").read_text())["pass"] is False


def test_an_answer_that_lacks_a_required_string_fails_pass(tmp_path):
    rd = _run_dir(tmp_path, answer_must_contain=["//cpp/x:t_host"])
    assert _grade(tmp_path, rd)["metrics"]["answer_ok"] is False  # no answer.txt: an empty answer
    assert _grade(tmp_path, rd)["pass"] is False
    (rd / "answer.txt").write_text("ran //cpp/x:t_host\n")
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["answer_ok"] is True and doc["pass"] is True


def test_the_oracle_answer_is_the_tasks_own(tmp_path):
    write(tmp_path / "task", "x.patch", "")
    raw = {"commands": [{"argv": ["x"]}], "answer_must_contain": ["t"], "oracle_answer": "run t"}
    assert command.oracle(raw, tmp_path / "task") == "run t"
    assert command.oracle({"commands": [{"argv": ["x"]}]}, tmp_path / "task") == ""
    assert command.task_problems({**raw, "answer_must_contain": []}) != []


def test_a_hidden_build_file_is_read_from_its_oracle_name():
    from dokimi.repos.graders.hidden_tests import hidden_source

    present = {"cpp/BUILD.oracle", "x.cpp"}.__contains__
    assert hidden_source("cpp/BUILD", present) == "cpp/BUILD.oracle"
    assert hidden_source("x.cpp", present) == "x.cpp"
    assert hidden_source("y.cpp", present) is None


def test_a_hidden_non_build_file_is_not_read_from_an_oracle_name():
    from dokimi.repos.graders.hidden_tests import hidden_source

    assert hidden_source("x.cpp", {"x.cpp.oracle"}.__contains__) is None


def test_a_reference_patch_or_hidden_test_path_must_stay_in_the_task(tmp_path):
    assert command.task_problems({"commands": [{"argv": ["x"]}], "setup_patch": "../x.patch"})
    assert command.task_problems({"commands": [{"argv": ["x"]}], "setup_patches": ["ok.patch", "/abs.patch"]})
    assert command.task_problems({"commands": [{"argv": ["x"]}], "hidden_tests": ["../escape.py"]})
    with pytest.raises(ValueError, match="setup_patch"):
        command.oracle({"commands": [{"argv": ["x"]}], "setup_patch": "../x.patch"}, tmp_path / "task")


def test_null_reference_and_hidden_fields_are_absent_not_problems():
    base = {"commands": [{"argv": ["x"]}]}
    assert command.task_problems({**base, "setup_patch": None, "setup_patches": None}) == []
    assert command.task_problems({**base, "hidden_files": [], "hidden_tests": ["../escape.py"]})


def test_a_falsy_invalid_reference_or_hidden_value_is_still_a_problem():
    base = {"commands": [{"argv": ["x"]}]}
    assert command.task_problems({**base, "setup_patch": 0})
    assert command.task_problems({**base, "hidden_files": "", "hidden_tests": ["ok.py"]})


@pytest.mark.parametrize(("argv", "valid"), [(["git", "commit", "-m", ""], True), (["", "arg"], False),
                                             (["git", "\0"], False)])
def test_argv_keeps_empty_arguments_but_requires_an_executable(argv, valid):
    assert (not command.task_problems({"commands": [{"argv": argv}]})) is valid


@pytest.mark.parametrize(("text", "denied", "forbidden"), [
    ("echo bazel", False, False), ("'bazel' test //a:b", False, True),
    ("env -u A /usr/bin/bazel test //a:b", False, True), ("bazel test //a:b", True, False),
    ('printf "%s\\n" "x; bazel"', False, False),
    ("sh -c 'bazel test //a:b'", False, True),
    ("cd x && bash -lc 'bazel test //a:b'", False, True),
    ("env /bin/bash -l -c \"sh -c 'bazel test //a:b'\"", False, True),
    ("""sh -c 'echo "bazel test //a:b"'""", False, False),
    ("bash -lc 'echo ok' bazel 'bazel test //a:b'", False, False),
    ("bash script.sh -c 'bazel test //a:b'", False, False),
    ("echo sh -c 'bazel test //a:b'", False, False),
    ("bash -n -c 'bazel test //a:b'", False, False),
    ("bash --noprofile -c -- 'bazel test //a:b' task", False, True),
    ("bash -lc 'echo ok' && bazel test //a:b", False, True),
    ("bash -c", False, False),
    ("bash -o pipefail -c 'bazel test //a:b'", False, True),
    ("bash -O extglob -c 'bazel test //a:b'", False, True),
    ("/bin/bash -clo pipefail 'bazel test //a:b' -n", False, True),
    ("bash -ec +O extglob - 'bazel test //a:b'", False, True),
    ("bash -o noexec -c 'bazel test //a:b'", False, False),
    ("bash -n +o noexec -c 'bazel test //a:b'", False, True),
    ("bash -oc 'bazel test //a:b'", False, False),
    ("bash -o -c 'bazel test //a:b'", False, False),
    ("bash -o pipefail -c 'echo ok' -O 'bazel test //a:b'", False, False),
    ("zsh -o NO_EXEC -c 'bazel test //a:b'", False, False),
    ("zsh -o n_o_E_x_e_C -c 'bazel test //a:b'", False, False),
    ("zsh +o E_X_E_C -c 'bazel test //a:b'", False, False),
    ("zsh -n -o E_X_E_C -c 'bazel test //a:b'", False, True),
    ("zsh -n +o NO_EXEC -c 'bazel test //a:b'", False, True),
    ("zsh -coNO_EXEC 'bazel test //a:b'", False, False),
    ("zsh -n +oNO_EXEC +c 'bazel test //a:b'", False, True),
    ("zsh --NO_EXEC -c 'echo ok' && bazel test //a:b", False, True),
    ("zsh --NO_EXEC -c 'bazel test //a:b'", False, False),
    ("zsh --NO_EXEC --EXEC -c 'bazel test //a:b'", False, True),
    ("zsh -oPIPE_FAIL -c 'bazel test //a:b'", False, True),
    ("zsh -D -c 'bazel test //a:b'", False, True),
    ("zsh -oNOT_A_REAL_OPTION -c 'bazel test //a:b'", False, False),
    ("zsh -o NOT_A_REAL_OPTION -c 'bazel test //a:b'", False, False),
    ("zsh +oNOT_A_REAL_OPTION -c 'bazel test //a:b'", False, False),
    ("zsh -o NO_NO_EXEC -c 'bazel test //a:b'", False, False),
    ("zsh -o NO_PIPE_FAIL --HASH_ALL -c 'bazel test //a:b'", False, True),
    ("zsh -oBRACE_EXPAND -c 'bazel test //a:b'", False, True),
    ("zsh -onot_a_real_option -c 'bazel test //a:b'; bazel test //a:b", False, True),
    ("bash -o not_a_real_option -c 'bazel test //a:b'", False, False),
    ("bash -O not_a_real_option -c 'bazel test //a:b'", False, False),
    ("bash -o extglob -c 'bazel test //a:b'", False, False),
    ("bash -O pipefail -c 'bazel test //a:b'", False, False),
    ("bash -O '' -c 'bazel test //a:b'", False, False),
    ("bash -O extglob +o noclobber -c 'bazel test //a:b'", False, True),
    ("sh -o noclobber -c 'bazel test //a:b'", False, True),
])
def test_forbidden_command_matching_uses_executable_positions(tmp_path, text, denied, forbidden):
    task = _hidden_task(tmp_path, commands=[{"argv": ["true"]}], forbid_commands=["bazel"])
    rd = _run_dir(tmp_path, **task.raw)
    write(rd, "events.jsonl", json.dumps({"kind": "command", "text": text, "denied": denied}) + "\n")
    _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
    doc = _grade(tmp_path, rd)
    assert doc["metrics"]["forbidden_run"] is forbidden
    assert doc["pass"] is (not forbidden)


def test_docker_session_requires_its_mount_source(tmp_path):
    docker = DockerRunner(runner=process.FakeRunner())
    out, err = tmp_path / "stdout", tmp_path / "stderr"
    missing = ContainerSpec("image", ["sleep"], mounts=[Mount(tmp_path / "missing", "/m")])
    with pytest.raises(DockerError, match="mount source does not exist"), docker.session(missing, stdout=out, stderr=err):
        pytest.fail("a session started without its mount source")
    present = ContainerSpec("image", ["sleep"], mounts=[Mount(tmp_path, "/m")])
    with docker.session(present, stdout=out, stderr=err):
        pass


def test_docker_session_streams_input_only_for_steps_that_supply_it(tmp_path):
    runner = process.FakeRunner()
    docker = DockerRunner(runner=runner)
    out, err = tmp_path / "stdout", tmp_path / "stderr"
    spec = ContainerSpec("image", ["sleep"], name="test-session")
    with docker.session(spec, stdout=out, stderr=err) as box:
        box.exec(["git", "apply", "-"], stdout=out, stderr=err, timeout_s=1, input=b"patch\n")
        box.exec(["true"], stdout=out, stderr=err, timeout_s=1)
    _, patch, regular, _ = runner.calls
    assert patch.argv[1:] == ("exec", "-i", "test-session", "git", "apply", "-")
    assert patch.input == b"patch\n"
    assert regular.argv[1:] == ("exec", "test-session", "true")
    assert regular.input is None


def _agent_run(tmp_path: Path, agent: dict[str, str]) -> Path:
    """A run dir whose workspace holds what the agent left: ``agent`` maps each path to its text."""
    rd = tmp_path / "rd"
    (rd / "workspace").mkdir(parents=True)
    for rel, text in agent.items():
        write(rd / "workspace", rel, text)
    return rd


def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file()}


def test_the_workspace_is_as_the_agent_left_it_once_the_hidden_files_are_graded(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py", "tests/test_b.py", "deep/x/test_c.py"])
    write(tmp_path / "content/t", "hidden/tests/test_b.py", "def test_b():\n    pass\n")
    write(tmp_path / "content/t", "hidden/deep/x/test_c.py", "def test_c():\n    pass\n")
    agent = {"tests/test_a.py": "agent's own\n", "src/app.py": "x = 1\n"}
    rd = _agent_run(tmp_path, agent)
    (rd / "task.json").write_text(json.dumps(task.raw))
    runner = FakeRunner()
    _run_commands(_ctx(tmp_path, runner), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
    assert json.loads((rd / command.RECORD).read_text())["problem"] is None  # the hidden files were staged
    assert _tree(rd / "workspace") == agent  # the agent's copy is back, the hidden files that it lacked are gone
    assert not (rd / "workspace/deep").exists()  # and so are the directories the staging made


@pytest.mark.parametrize("agent", [{}, {"tests/test_a.py": "agent's own\n"}])
def test_a_staged_link_is_cleared_and_its_backup_removed(tmp_path, monkeypatch, agent):
    elsewhere = tmp_path / "system-temp"
    elsewhere.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    outside = tmp_path / "outside"
    write(outside, "keep.txt", "keep\n")
    rd = _agent_run(tmp_path, agent)
    staged = rd / "workspace/tests/test_a.py"
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"])
    runner = FakeRunner()

    def replace_link(*args, **kwargs):
        staged.unlink()
        staged.symlink_to(outside, target_is_directory=True)
        return ContainerResult(returncode=0, timed_out=False, wall_s=0)

    monkeypatch.setattr(runner, "_host_process", replace_link)
    with _staged_commands(_ctx(tmp_path, runner), task, rd, "none", [Mount(rd, RUN_DIR)], None):
        backup, = rd.parent.glob("dokimi-hidden-*")
        assert not list(elsewhere.iterdir())
        if agent:
            assert (backup / "tests/test_a.py").read_text() == agent["tests/test_a.py"]

    assert _tree(rd / "workspace") == agent
    assert not staged.is_symlink()
    assert _tree(outside) == {"keep.txt": "keep\n"}
    assert not backup.exists()


@pytest.mark.parametrize("primary_error", [False, True])
def test_check_records_a_restore_failure_and_the_grading_error(tmp_path, monkeypatch, primary_error):
    from dokimi.repos import selfcheck

    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"])
    runner = FakeRunner()
    original_run = runner.run
    work = tmp_path / "check"

    def prepare(ctx, task, rd):
        write(rd, "workspace/tests/test_a.py", "agent's own\n")
        (rd / "task.json").write_text(json.dumps(task.raw))

    def grade(spec, **kwargs):
        result = original_run(spec, **kwargs)
        if spec.survives_halt and "-I" in spec.argv and "grade" in spec.argv:
            tests = work / "t__null/workspace/tests"
            if tests.is_dir():
                shutil.rmtree(tests)
                tests.write_text("no longer a directory")
                if primary_error:
                    raise ContainerError("grade container died")
        return result

    monkeypatch.setattr(selfcheck, "_prepare", prepare)
    monkeypatch.setattr(selfcheck, "_oracle_applies", lambda task: False)
    monkeypatch.setattr(selfcheck, "probe_host", lambda *args: {})
    monkeypatch.setattr(runner, "run", grade)

    result, = run_check(_ctx(tmp_path, runner), [task], work, jobs=2)

    assert result["verdict"] == "broken"
    problem, = result["problems"]
    if primary_error:
        assert problem.startswith("null: grade container died\n")
    assert "cannot restore hidden files" in problem
    backup, = work.glob("dokimi-hidden-*")
    assert str(backup) in problem
    assert (backup / "tests/test_a.py").read_text() == "agent's own\n"
    assert json.loads((work / "check.json").read_text())["tasks"] == [result]


@pytest.mark.parametrize("failed", [ContainerResult(returncode=3, timed_out=False, wall_s=0),
                                    ContainerResult(returncode=-9, timed_out=True, wall_s=0)])
def test_a_failed_grade_is_reported_before_the_restore_failure(tmp_path, monkeypatch, failed):
    breaks = "import shutil; shutil.rmtree('tests'); open('tests', 'w').write('not a directory')"
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], commands=[{"argv": [PY, "-c", breaks]}])
    rd = _agent_run(tmp_path, {"tests/test_a.py": "agent's own\n"})
    (rd / "task.json").write_text(json.dumps(task.raw))
    runner = FakeRunner()
    real_run = runner.run

    def grade(spec, **kwargs):
        real_run(spec, **kwargs)  # the grader runs, and its container then fails
        return failed

    monkeypatch.setattr(runner, "run", grade)

    with pytest.raises(ContainerError) as error:
        run_entry(_ctx(tmp_path, runner), "grade", task, rd, "none")

    assert str(error.value) == ("grade timed out" if failed.timed_out else "grade exited 3")
    note, = error.value.__notes__
    backup, = tmp_path.glob("dokimi-hidden-*")
    assert note.startswith(f"cannot restore hidden files (saved originals under {backup})")


def test_a_regrade_of_the_same_run_gives_the_same_verdict_and_leaves_the_same_tree(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], regression=[
        {"name": "reg", "argv": [PY, "-c", "import sys; sys.exit(0)"]}])
    agent = {"tests/test_a.py": "agent's own\n", "src/app.py": "x = 1\n"}
    rd = _agent_run(tmp_path, agent)
    (rd / "task.json").write_text(json.dumps(task.raw))
    verdicts = []
    for _ in range(2):
        _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
        assert _tree(rd / "workspace") == agent  # a regrade starts from the agent's tree, not the grader's files
        verdicts.append(_grade(tmp_path, rd))
    assert verdicts[0] == verdicts[1] and verdicts[0]["pass"] is True


def test_command_grade_checks_the_artifact_and_root_cause_before_restoring_hidden_files(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py", "out/result.txt"],
                        artifact="out/result.txt", root_cause={"file": "tests/test_a.py", "must_contain": "def test_a"})
    write(task.dir, "hidden/out/result.txt", "graded\n")
    agent = {"tests/test_a.py": "agent's own\n"}
    rd = _agent_run(tmp_path, agent)
    (rd / "task.json").write_text(json.dumps(task.raw))
    result = run_entry(_ctx(tmp_path, FakeRunner()), "grade", task, rd, "none")
    assert result.returncode == 0
    grade = json.loads((rd / "grade.json").read_text())
    assert grade["pass"] is True
    assert grade["metrics"]["artifact_ok"] is True
    assert grade["metrics"]["root_cause_fixed"] is True
    assert _tree(rd / "workspace") == agent


def test_a_hidden_file_is_restored_if_the_command_removes_its_parent(tmp_path):
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"],
                        commands=[{"argv": [PY, "-c", "import shutil; shutil.rmtree('tests')"]}])
    agent = {"tests/test_a.py": "agent's own\n"}
    rd = _agent_run(tmp_path, agent)

    _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)

    assert _tree(rd / "workspace") == agent


@pytest.mark.parametrize("target", ["../missing-target", "../dir"])
def test_the_agents_own_link_at_a_hidden_path_is_back_after_the_grade(tmp_path, target):
    check = "import os, sys; p = 'tests/test_a.py'; sys.exit(os.path.islink(p) or not os.path.isfile(p))"
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], commands=[{"argv": [PY, "-c", check]}])
    rd = _agent_run(tmp_path, {})
    (rd / "workspace/dir").mkdir()
    link = rd / "workspace/tests/test_a.py"
    link.parent.mkdir()
    link.symlink_to(target)

    _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)

    record = json.loads((rd / command.RECORD).read_text())
    assert record["problem"] is None and [e["rc"] for e in record["groups"]["commands"]] == [0]
    assert link.is_symlink() and os.readlink(link) == target


@pytest.mark.parametrize("agent", [{}, {"tests/test_a.py": "agent's own\n"}])
def test_a_directory_at_a_staged_path_is_removed_before_restoring_the_agent_file(tmp_path, agent):
    replace = (
        "from pathlib import Path\n"
        "p = Path('tests/test_a.py')\n"
        "p.unlink()\n"
        "p.mkdir()\n"
        "(p / 'generated.txt').write_text('generated')\n"
    )
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py"], commands=[{"argv": [PY, "-c", replace]}])
    rd = _agent_run(tmp_path, agent)

    _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)

    assert _tree(rd / "workspace") == agent
    assert (rd / "workspace/tests/test_a.py").is_file() is bool(agent)
    assert not (rd / "workspace/tests/test_a.py").is_dir()


@pytest.mark.parametrize("replace_root", [False, True])
def test_a_link_inserted_during_grading_preserves_outside_files_and_the_backup(tmp_path, monkeypatch, replace_root):
    outside = tmp_path / "outside"
    agent = {"tests/test_a.py": "agent's own\n", "other/test_b.py": "another agent file\n"}
    rd = _agent_run(tmp_path, agent)
    replaced = rd / ("workspace" if replace_root else "workspace/tests")
    prefix = "tests/" if replace_root else ""
    write(outside, prefix + "test_a.py", "outside\n")
    (outside / (prefix + "created")).mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    replace = (
        "import shutil, sys\n"
        "from pathlib import Path\n"
        "p = Path(sys.argv[1])\n"
        "shutil.rmtree(p)\n"
        "p.symlink_to(sys.argv[2], target_is_directory=True)\n"
    )
    task = _hidden_task(tmp_path, hidden_files=[*agent, "tests/created/test_c.py"],
                        commands=[{"argv": [PY, "-c", replace, str(replaced), str(outside)]}])
    write(task.dir, "hidden/other/test_b.py", "staged\n")
    write(task.dir, "hidden/tests/created/test_c.py", "staged\n")

    with pytest.raises(ContainerError, match="symbolic link") as error:
        _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)

    assert (outside / (prefix + "test_a.py")).read_text() == "outside\n"
    assert (outside / (prefix + "created")).is_dir()
    backup, = tmp_path.glob("dokimi-hidden-*")
    assert str(backup) in str(error.value).splitlines()[0]
    assert (backup / "tests/test_a.py").read_text() == agent["tests/test_a.py"]
    if replace_root:
        assert (backup / "other/test_b.py").read_text() == agent["other/test_b.py"]
    else:
        assert (rd / "workspace/other/test_b.py").read_text() == agent["other/test_b.py"]
        assert not (backup / "other/test_b.py").exists()


def test_the_hidden_tests_grader_takes_its_files_back_too(tmp_path):
    task = _hidden_task(tmp_path, grader="dokimi:hidden_tests", hidden_tests=["tests/test_a.py"])
    manifest = parse_manifest({**MANIFEST, "entry_points": {**MANIFEST["entry_points"], "test": f"{PY} -c pass {{out}} {{tests}}"}})
    agent = {"tests/test_a.py": "agent's own\n", "src/app.py": "x = 1\n"}
    rd = _agent_run(tmp_path, agent)
    ctx = EvalContext(manifest=manifest, git_dir=tmp_path, content_dir=tmp_path / "content", image="img",
                      runner=FakeRunner(), entry_timeout_s=3600)
    _run_hidden_tests(ctx, task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
    record = json.loads((rd / hidden_tests.RUN_RECORD).read_text())
    assert record["rc"] == 0  # the test command ran with the hidden file staged
    assert _tree(rd / "workspace") == agent


def test_a_link_on_the_way_of_a_hidden_file_is_neither_written_nor_cleared(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "test_x.py").write_text("host\n", encoding="utf-8")
    task = _hidden_task(tmp_path, hidden_files=["tests/test_a.py", "link/test_x.py"])
    write(tmp_path / "content/t", "hidden/link/test_x.py", "def test_x():\n    pass\n")
    rd = _agent_run(tmp_path, {"tests/test_a.py": "agent's own\n"})
    (rd / "workspace/link").symlink_to(outside)
    _run_commands(_ctx(tmp_path, FakeRunner()), task, rd, "none", [Mount(rd.resolve(), RUN_DIR)], None)
    assert "symbolic link" in json.loads((rd / command.RECORD).read_text())["problem"]
    assert (outside / "test_x.py").read_text(encoding="utf-8") == "host\n"  # the host file is not the task's to touch
    assert (rd / "workspace/link").is_symlink()
    assert (rd / "workspace/tests/test_a.py").read_text(encoding="utf-8") == "agent's own\n"
