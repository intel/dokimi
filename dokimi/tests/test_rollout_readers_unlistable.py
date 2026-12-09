# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1509: a jobs or job directory that cannot be listed is an error naming it, not a run with no rollout.

The reward files of a command cell's output dir are read the same way: a directory under it that cannot be listed is
the cell's error, not a cell whose exit code is the reward."""

from __future__ import annotations

import errno
import ntpath
import os
import posixpath
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.harnesses import command, load_task
from dokimi.harnesses.benchflow import remove_rollout_containers, rollout_dirs, rollout_results
from dokimi.harnesses.command import _command_verdict, _reward_files, read_harbor_job
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.rollouts import cannot_list, look_for_rollouts, unreadable_or
from dokimi.process import FakeRunner, reply
from tests.test_benchflow_harness import _Bench, _task


@contextmanager
def unlistable(path: Path):
    """``path`` at mode 111 for the block: a process that is not root cannot list it."""
    path.chmod(0o111)
    try:
        try:
            os.listdir(path)
        except PermissionError:
            yield
        else:
            pytest.skip("this process lists a mode 111 directory (root)")
    finally:
        path.chmod(0o700)


@pytest.fixture
def jobs(tmp_path: Path) -> Path:
    (tmp_path / "jobs" / "j1" / "t__abc").mkdir(parents=True)
    (tmp_path / "jobs" / "j1" / "t__abc" / "result.json").write_text("{}", encoding="utf-8")
    (tmp_path / "jobs" / "j1" / "stray__file").write_text("not a rollout", encoding="utf-8")
    return tmp_path / "jobs"


def test_rollout_readers_list_the_rollouts_and_refuse_a_directory_they_cannot_list(jobs: Path):
    assert [p.name for p in rollout_dirs(jobs)] == ["t__abc"]
    assert [p.name for p in rollout_results(jobs)] == ["result.json"]
    for directory in (jobs, jobs / "j1"):
        with unlistable(directory):
            for reader in (rollout_dirs, rollout_results):
                with pytest.raises(PermissionError, match=str(directory)):
                    reader(jobs)


def test_rollout_readers_return_nothing_for_a_missing_jobs_directory(jobs: Path):
    assert rollout_dirs(jobs / "missing") == [] and rollout_results(jobs / "missing") == []


def test_a_cleanup_after_a_timeout_goes_on_when_the_jobs_directory_cannot_be_listed(jobs: Path):
    with unlistable(jobs):
        assert remove_rollout_containers(jobs) == []


def test_a_cleanup_after_a_timeout_removes_the_rollouts_of_the_job_directories_it_can_list(jobs: Path):
    (jobs / "j2").mkdir()
    fake = FakeRunner(lambda call: reply("c1\n" if call.argv[1] == "ps" else ""))
    with unlistable(jobs / "j2"):
        assert remove_rollout_containers(jobs, runner=fake) == ["t__abc"]


def test_a_command_cell_whose_output_subdirectory_vanishes_mid_walk_has_no_verdict(tmp_path: Path, monkeypatch):
    out = tmp_path / "out"
    (out / "gone").mkdir(parents=True)
    (out / "reward.txt").write_text("0", encoding="utf-8")
    real_scandir = os.scandir

    def scandir(path):
        if os.fspath(path) == str(out / "gone"):
            raise FileNotFoundError(2, "No such file or directory", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    reward, metrics = _command_verdict(out, 0, "", "")
    assert reward is None
    assert metrics == {"solver_error": f"no verdict: cannot list {out / 'gone'}: No such file or directory"}


def test_a_command_cell_with_an_unreadable_reward_file_says_it_cannot_read_it(tmp_path: Path):
    (tmp_path / "reward.txt").write_text("1", encoding="utf-8")
    (tmp_path / "reward.txt").chmod(0o000)
    try:
        try:
            (tmp_path / "reward.txt").read_bytes()
        except PermissionError:
            reward, metrics = _command_verdict(tmp_path, 0, "", "")
        else:
            pytest.skip("this process reads a mode 000 file (root)")
    finally:
        (tmp_path / "reward.txt").chmod(0o600)
    assert reward is None
    assert metrics == {"solver_error": f"no verdict: cannot read {tmp_path / 'reward.txt'}: Permission denied"}


def test_a_read_error_with_no_reason_text_is_worded_by_the_error_itself(tmp_path: Path, monkeypatch):
    (tmp_path / "reward.txt").write_text("1", encoding="utf-8")

    def broken(self):
        raise OSError("boom")

    monkeypatch.setattr(Path, "read_bytes", broken)
    assert _command_verdict(tmp_path, 0, "", "") == (None, {"solver_error": f"no verdict: cannot read {tmp_path / 'reward.txt'}: boom"})


@pytest.mark.parametrize("name", ["jobs", "j1"])
def test_a_harbor_cell_reports_the_directory_it_could_not_list(jobs: Path, name: str):
    directory = jobs if name == "jobs" else jobs / "j1"
    with unlistable(directory):
        reward, metrics = read_harbor_job(jobs, 0)
    assert reward is None and metrics == {"n_trials": 0, "error": f"harbor: cannot list {directory}: Permission denied"}


def test_a_harbor_cell_keeps_its_other_results(jobs: Path, tmp_path: Path):
    assert read_harbor_job(jobs, 0)[1]["n_trials"] == 1
    assert read_harbor_job(jobs / "missing", 0) == (None, {"n_trials": 0, "error": "harbor: no Harbor result.json (exit 0)"})
    (tmp_path / "job-only" / "j").mkdir(parents=True)
    (tmp_path / "job-only" / "j" / "result.json").write_text("{}", encoding="utf-8")
    assert read_harbor_job(tmp_path / "job-only", 3)[1]["error"] == "harbor: a job result.json but no trial result.json (exit 3)"


def test_a_command_cell_names_a_directory_it_could_not_list_instead_of_reading_its_exit_code_as_the_reward(tmp_path: Path):
    out = tmp_path / "out"
    (out / "sub" / "deep").mkdir(parents=True)
    (out / "sub" / "deep" / "reward.txt").write_text("0", encoding="utf-8")
    assert _command_verdict(out, 0, "", "") == (0.0, {})
    with unlistable(out / "sub"):
        reward, metrics = _command_verdict(out, 0, "", "")
    assert reward is None
    assert metrics == {"solver_error": f"no verdict: cannot list {out / 'sub'}: Permission denied"}


def test_a_command_cell_whose_output_dir_sits_behind_an_unsearchable_directory_has_no_verdict(tmp_path: Path, monkeypatch):
    parent = tmp_path / "parent"
    (parent / "out").mkdir(parents=True)
    (parent / "out" / "reward.txt").write_text("0", encoding="utf-8")
    # Python 3.14 Path.is_dir() answers False for a path it cannot stat because of permissions
    monkeypatch.setattr(Path, "is_dir", lambda self, **kw: os.path.isdir(self))
    parent.chmod(0o600)
    try:
        try:
            os.stat(parent / "out")
        except PermissionError:
            reward, metrics = _command_verdict(parent / "out", 0, "", "")
        else:
            pytest.skip("this process searches a mode 600 directory (root)")
    finally:
        parent.chmod(0o700)
    assert reward is None
    assert metrics == {"solver_error": f"no verdict: cannot list {parent / 'out'}: Permission denied"}


def test_a_file_as_the_output_dir_holds_no_reward_file(tmp_path: Path):
    (tmp_path / "f").write_text("0", encoding="utf-8")
    assert _reward_files(tmp_path / "f") == []


def test_a_command_cell_with_no_reward_file_keeps_its_exit_code_verdict(tmp_path: Path):
    (tmp_path / "out").mkdir()
    for output_dir in (tmp_path / "out", tmp_path / "missing", None):
        assert _command_verdict(output_dir, 0, "", "") == (1.0, {})
        assert _command_verdict(output_dir, 1, "", "") == (0.0, {})


@pytest.mark.parametrize("name", ["jobs", "j1"])
def test_a_benchflow_cell_reports_the_directory_it_could_not_list(tmp_path: Path, name: str):
    def bench(cmd, cwd):
        jobs = Path(cmd[cmd.index("--jobs-dir") + 1])
        rollout = jobs / "j1" / "sb-task__0"
        rollout.mkdir(parents=True)
        (rollout / "result.json").write_text("{}", encoding="utf-8")
        (jobs if name == "jobs" else jobs / "j1").chmod(0o111)
        return 0, "", ""

    (tmp_path / "probe").mkdir()
    with unlistable(tmp_path / "probe"):  # skips when this process lists a mode 111 directory (root)
        task = load_task(_task(tmp_path))
        harness = create_harness("benchflow:claude-agent-acp", runner=_Bench(bench))
        directory = tmp_path / "o" / "jobs" if name == "jobs" else tmp_path / "o" / "jobs" / "j1"
        try:
            res = harness.run(task, model="m", output_dir=tmp_path / "o")
        finally:
            for path in (tmp_path / "o" / "jobs", tmp_path / "o" / "jobs" / "j1"):
                path.chmod(0o700)
    assert res.reward is None and res.metrics["n_attempts"] == 0
    assert res.metrics["error"] == f"benchflow: cannot list {directory}: Permission denied"


def test_a_benchflow_timeout_keeps_the_directory_it_could_not_list_in_its_error(tmp_path: Path):
    def bench(cmd, cwd):
        jobs = Path(cmd[cmd.index("--jobs-dir") + 1])
        (jobs / "j1" / "sb-task__0").mkdir(parents=True)
        jobs.chmod(0o111)
        return 124, "", "", True

    (tmp_path / "probe").mkdir()
    with unlistable(tmp_path / "probe"):
        task = load_task(_task(tmp_path))
        harness = create_harness("benchflow:claude-agent-acp", runner=_Bench(bench))
        try:
            res = harness.run(task, model="m", output_dir=tmp_path / "o")
        finally:
            (tmp_path / "o" / "jobs").chmod(0o700)
    assert res.metrics["timed_out"] is True
    assert res.metrics["error"] == (f"benchflow: bench killed after {res.metrics['timeout_sec']:.0f}s (outer budget); "
                                    f"benchflow: cannot list {tmp_path / 'o' / 'jobs'}: Permission denied")


def test_a_reward_file_is_found_by_the_platforms_name_comparison_and_read_by_its_canonical_name(tmp_path: Path, monkeypatch):
    (tmp_path / "REWARD.TXT").write_text("0", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "REWARD.JSON").write_text('{"reward": 0.5}', encoding="utf-8")
    monkeypatch.setattr(command, "normcase", posixpath.normcase)
    assert _reward_files(tmp_path) == []
    assert _command_verdict(tmp_path, 0, "", "") == (1.0, {})
    monkeypatch.setattr(command, "normcase", ntpath.normcase)
    assert [p.name for p in _reward_files(tmp_path)] == ["REWARD.TXT", "REWARD.JSON"]
    assert _command_verdict(tmp_path, 0, "", "") == (0.0, {})
    (tmp_path / "REWARD.TXT").unlink()
    assert _command_verdict(tmp_path, 0, "", "") == (0.5, {})


def test_the_rollout_lookup_gives_the_error_with_no_result_and_no_attempt(jobs: Path):
    assert look_for_rollouts(jobs) == ([jobs / "j1" / "t__abc" / "result.json"], 1, None)
    with unlistable(jobs):
        assert look_for_rollouts(jobs) == ([], 0, f"benchflow: cannot list {jobs}: Permission denied")


def test_a_dangling_result_link_stays_listed_with_the_other_rollouts_of_its_job(jobs: Path):
    (jobs / "j1" / "t__bad").mkdir()
    (jobs / "j1" / "t__bad" / "result.json").symlink_to(jobs / "gone.json")
    (jobs / "j1" / "t__ok").mkdir()
    (jobs / "j1" / "t__ok" / "result.json").symlink_to(jobs / "j1" / "t__abc" / "result.json")
    found, attempts, error = look_for_rollouts(jobs)
    assert error is None and attempts == 3
    assert sorted(p.parent.name for p in found) == ["t__abc", "t__bad", "t__ok"]


def test_a_benchflow_cell_names_a_result_link_it_cannot_read(tmp_path: Path):
    def bench(cmd, cwd):
        jobs = Path(cmd[cmd.index("--jobs-dir") + 1])
        (jobs / "j1" / "sb-task__0").mkdir(parents=True)
        (jobs / "j1" / "sb-task__0" / "result.json").symlink_to(jobs / "gone.json")
        return 0, "", ""

    task = load_task(_task(tmp_path))
    res = create_harness("benchflow:claude-agent-acp", runner=_Bench(bench)).run(task, model="m", output_dir=tmp_path / "o")
    link = tmp_path / "o" / "jobs" / "j1" / "sb-task__0" / "result.json"
    assert res.reward is None and res.metrics["n_attempts"] == 1
    assert res.metrics["error"] == f"benchflow: cannot read {link}: {os.strerror(errno.ENOENT)}"


def test_a_readable_result_gives_the_message_asked_for_and_a_pipe_is_not_waited_on(tmp_path: Path):
    plain = tmp_path / "result.json"
    plain.write_text("{}")
    assert unreadable_or(plain, "other") == "other"
    pipe = tmp_path / "pipe.json"
    os.mkfifo(pipe)
    assert unreadable_or(pipe, "other") == "other"


def test_a_read_error_is_worded_with_the_file_it_names_else_the_one_asked_for_and_its_reason(monkeypatch):
    def refuse(error):
        def opener(path, flags):
            raise error

        monkeypatch.setattr(os, "open", opener)

    refuse(PermissionError(13, "Permission denied", "/x/other.json"))
    assert unreadable_or(Path("/x/result.json"), "o") == "benchflow: cannot read /x/other.json: Permission denied"
    refuse(OSError("boom"))
    assert unreadable_or(Path("/x/result.json"), "o") == "benchflow: cannot read /x/result.json: boom"


def test_a_listing_error_names_its_directory_else_the_one_asked_for_and_gives_its_reason():
    assert cannot_list(PermissionError(13, "Permission denied", "/x/j1"), Path("/x")) == "cannot list /x/j1: Permission denied"
    assert cannot_list(OSError("boom"), Path("/x")) == "cannot list /x: boom"


def test_the_reward_files_are_the_reward_txt_files_then_the_reward_json_files_at_any_depth(tmp_path: Path):
    for rel in ("a/reward.txt", "reward.txt", "b/c/reward.json", "notes.txt", "reward.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("1", encoding="utf-8")
    assert [p.relative_to(tmp_path).as_posix() for p in _reward_files(tmp_path)] == ["a/reward.txt", "reward.txt", "b/c/reward.json"]
    assert _reward_files(tmp_path / "missing") == []


def test_a_printed_reward_counts_unless_the_command_never_finished(tmp_path: Path):
    assert _command_verdict(tmp_path, 1, "reward: 0.5", "") == (0.5, {})
    assert _command_verdict(tmp_path, 127, "reward: 0.5", "") == (None, {"solver_error": "no verdict: exit 127"})
