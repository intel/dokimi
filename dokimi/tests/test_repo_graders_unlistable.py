# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1628: the workspace artifact, the oracle files and the mutant patches of a built-in grader name a directory they
cannot list (contract §4.5), where a glob gave nothing and the artifact, the oracle files or the patches read as absent."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.repos.container import ContainerError
from dokimi.repos.graders import command, listing, main, mutation
from dokimi.repos.grading import _mutant_patches
from dokimi.repos.workspace import Task
from repo_eval_fixture import write
from unlistable_dir import unlistable, unsearchable

PKG = "cpp/pkg"
TARGET = f"//{PKG}:test_src"


def _command_run(tmp_path: Path, **task) -> Path:
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    (rd / "task.json").write_text(json.dumps({"id": "t", "grader": "dokimi:command",
                                              "commands": [{"argv": ["true"]}], **task}))
    record = {"problem": None, "groups": {"commands": [{"name": "c", "argv": ["true"], "rc": 0, "timed_out": False}]}}
    (rd / command.RECORD).write_text(json.dumps(record))
    return rd


def _mutation_raw(**extra) -> dict:
    return {"id": "t", "grader": "dokimi:mutation", "package": PKG, "oracle_targets": [TARGET], **extra}


def test_a_workspace_that_cannot_be_listed_is_a_grader_error_not_a_missing_artifact(tmp_path):
    rd = _command_run(tmp_path, artifact="*/out.txt")
    write(rd / "workspace", "sub/out.txt", "x\n")
    with unlistable(rd / "workspace"):
        doc = main.grade("command", tmp_path, rd)
    assert doc["pass"] is None
    assert f"cannot list {rd / 'workspace'}: " in doc["errors"][0]


def test_a_listable_workspace_gives_its_artifact_and_a_pattern_with_no_match_is_no_error(tmp_path):
    rd = _command_run(tmp_path, artifact="*/out.txt")
    write(rd / "workspace", "sub/out.txt", "x\n")
    doc = main.grade("command", tmp_path, rd)
    assert (doc["pass"], doc["details"]["artifact"]) == (True, "sub/out.txt")
    (rd / "workspace/sub/out.txt").unlink()
    doc = main.grade("command", tmp_path, rd)
    assert (doc["pass"], doc["metrics"]["artifact_ok"], doc["errors"]) == (False, False, [])


def test_a_directory_the_pattern_lists_below_the_workspace_is_named(tmp_path):
    rd = _command_run(tmp_path, artifact="**/out.txt")
    write(rd / "workspace", "a/b/keep.txt", "x\n")
    with unlistable(rd / "workspace/a/b"):
        with pytest.raises(OSError, match=f"cannot list {rd / 'workspace/a/b'}: "):
            command._artifact(rd, "**/out.txt")


def test_a_directory_that_is_only_searched_still_gives_its_artifact(tmp_path):
    rd = _command_run(tmp_path, artifact="sub/out.txt")
    write(rd / "workspace", "sub/out.txt", "x\n")
    with unlistable(rd / "workspace/sub"):
        assert command._artifact(rd, "sub/out.txt") == "sub/out.txt"


def test_matches_lists_what_glob_lists(tmp_path):
    for rel in ("a.txt", "d/b.txt", "d/e/c.txt", ".h/x.txt", "d/e/.x"):
        write(tmp_path, rel, "x\n")
    (tmp_path / "link").symlink_to(tmp_path / "d")
    for pattern in ("*", "**/*", "*/*.txt", "**/c.txt", "d/*/c.txt", "?.txt", "[ab].txt", "none/*", "./a.txt"):
        assert listing.matches(tmp_path, pattern) == sorted(tmp_path.glob(pattern)), pattern
    assert listing.matches(tmp_path / "missing", "**/*") == []
    assert listing.matches(tmp_path / "a.txt", "**") == []


def test_a_final_double_star_matches_files_as_the_running_glob_does(tmp_path):
    rd = _command_run(tmp_path, artifact="output/**")
    for rel in ("output/result.txt", "output/sub/b.txt", "output/.h"):
        write(rd / "workspace", rel, "x\n")
    (rd / "workspace/output/link").symlink_to(rd / "workspace/output/sub")
    ws = rd / "workspace"
    for pattern in ("output/**", "output/**/"):
        assert listing.matches(ws, pattern) == sorted(ws.glob(pattern)), pattern
    doc = main.grade("command", tmp_path, rd)
    assert doc["metrics"]["artifact_ok"] is (sys.version_info >= (3, 13))


def test_a_final_double_star_matches_directories_only_where_glob_does(tmp_path, monkeypatch):
    monkeypatch.setattr(listing, "_GLOB_FINAL_STARS_FILES", False)
    for rel in ("output/result.txt", "output/sub/b.txt"):
        write(tmp_path, rel, "x\n")
    assert listing.matches(tmp_path, "output/**") == [tmp_path / "output", tmp_path / "output/sub"]


def test_a_link_into_an_unsearchable_directory_is_not_followed_by_a_recursive_glob(tmp_path):
    write(tmp_path / "ws", "out.txt", "x\n")
    write(tmp_path / "away", "inner/f.txt", "x\n")
    (tmp_path / "ws/link").symlink_to(tmp_path / "away/inner")
    with unsearchable(tmp_path / "away"):
        assert listing.matches(tmp_path / "ws", "**/out.txt") == [tmp_path / "ws/out.txt"]


def test_a_directory_that_is_listed_but_not_searched_does_not_ungrade_a_passing_run(tmp_path):
    rd = _command_run(tmp_path, artifact="**/out.txt")
    write(rd / "workspace", "out.txt", "x\n")
    write(rd / "workspace", "sub/notes.txt", "x\n")
    sub = rd / "workspace/sub"
    sub.chmod(0o444)
    try:
        try:
            os.lstat(sub / "notes.txt")
        except PermissionError:
            doc = main.grade("command", tmp_path, rd)
        else:
            pytest.skip("this process searches a mode 444 directory (root)")
    finally:
        sub.chmod(0o700)
    assert (doc["pass"], doc["metrics"]["artifact_ok"], doc["errors"]) == (True, True, [])


def test_an_entry_whose_kind_cannot_be_read_is_not_a_directory(tmp_path, monkeypatch):
    write(tmp_path, "out.txt", "x\n")
    write(tmp_path, "d/out.txt", "x\n")

    class Entry:
        def __init__(self, name: str) -> None:
            self.name = name

        def is_dir(self, follow_symlinks: bool = True) -> bool:
            raise PermissionError(13, "Permission denied")

    @contextmanager
    def scandir(path):
        with os.scandir(path) as it:
            yield [Entry(e.name) for e in it]

    monkeypatch.setattr(listing, "os", SimpleNamespace(scandir=scandir, path=os.path))
    assert listing.matches(tmp_path, "**/out.txt") == [tmp_path / "out.txt"]


def test_a_trailing_slash_matches_directories_only(tmp_path):
    write(tmp_path, "out", "x\n")
    write(tmp_path, "d/out/f.txt", "x\n")
    write(tmp_path, "d/file", "x\n")
    for pattern in ("out/", "*/", "d/*/", "d/file/", "none/"):
        assert listing.matches(tmp_path, pattern) == [p for p in sorted(tmp_path.glob(pattern)) if p.is_dir()], pattern
    assert listing.matches(tmp_path, "out/") == []
    assert listing.matches(tmp_path, "d/*/") == [tmp_path / "d/out"]
    assert listing.matches(tmp_path, "out") == [tmp_path / "out"]


def test_an_oracle_directory_that_cannot_be_listed_fails_the_oracle(tmp_path):
    task_dir = tmp_path / "task"
    write(task_dir, f"oracle/{PKG}/test/ref.cpp", "int x;\n")
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    with unlistable(task_dir / f"oracle/{PKG}/test"):
        with pytest.raises(OSError, match=f"cannot list {task_dir / 'oracle' / PKG / 'test'}: "):
            mutation.oracle(_mutation_raw(), task_dir, rd)
    mutation.oracle(_mutation_raw(), task_dir, rd)
    assert (rd / "workspace" / PKG / "test/ref.cpp").read_text() == "int x;\n"


def test_the_grading_container_script_reports_an_unlistable_workspace(tmp_path):
    rd = _command_run(tmp_path, artifact="*/out.txt")
    write(rd / "workspace", "sub/out.txt", "x\n")
    with unlistable(rd / "workspace"):
        done = subprocess.run([sys.executable, "-I", "-B", str(Path(main.__file__)), "grade", "command",
                               str(tmp_path), str(rd)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    doc = json.loads((rd / "grade.json").read_text())
    assert doc["pass"] is None and "cannot list" in doc["errors"][0]


def test_a_mutants_directory_that_cannot_be_listed_is_named_not_a_missing_patch(tmp_path):
    task = Task(id="t", raw=_mutation_raw(), dir=tmp_path / "task")
    write(task.dir, "mutants/a.patch", "patch\n")
    write(task.dir, "mutants/skip.txt", "x\n")
    with unlistable(task.dir / "mutants"):
        with pytest.raises(ContainerError, match=f"task t: cannot list {task.dir / 'mutants'}: "):
            _mutant_patches(task)
    assert _mutant_patches(task) == [("mutants/a.patch", b"patch\n")]
