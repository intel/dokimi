# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2395: `explore run` exits 2 on a task tree it cannot use, before any arm (docs/quickstart.md, "Exit codes", row 2)."""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from tests.cli_refusal import refusal

needs_modes = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                                 reason="needs a read or search permission to be missing")


def _run(*argv):
    args = build_parser().parse_args(list(argv))
    with refusal() as outcome:
        args.func(args)
    return outcome


class Project:
    """A tasks root with one task, and a command arm that leaves a marker when it starts."""

    def __init__(self, root: Path):
        self.root = root
        self.tasks = root / "tasks"
        self.tasks.mkdir()
        self.task = self.tasks / "t.yaml"
        self.marker = root / "started"
        script = root / "arm.py"
        script.write_text(f"open({str(self.marker)!r}, 'w').close()\n", encoding="utf-8")
        self.arm = "command:" + shlex.join([Path(sys.executable).as_posix(), script.as_posix()])
        self.declare(None)

    def declare(self, repo_root: str | None) -> None:
        line = "" if repo_root is None else f"repo_root: {json.dumps(repo_root)}\n"
        self.task.write_text(f"id: t\nquery: q\nreferences:\n  - path: a.py\n{line}", encoding="utf-8")

    def explore(self, *options, arm=None):
        return _run("explore", "run", "--all", "--tasks-root", str(self.tasks), "--arm", arm or self.arm,
                    "--out-dir", str(self.root / "out"), *options)


def _refused(project: Project, message: str, *options) -> None:
    outcome = project.explore(*options)
    assert outcome.code == 2
    assert message in outcome.err
    assert not (project.root / "out").exists()
    assert not project.marker.exists()


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


def _bad_tree(root: Path, shape: str) -> str:
    """The path of a tree of ``shape`` under ``root``, as a user would type it."""
    if shape == "long-name":
        return str(root / ("a" * 300))
    tree = root / "tree"
    if shape == "file":
        tree.write_text("x", encoding="utf-8")
    elif shape == "dangling-link":
        tree.symlink_to(root / "nothing")
    elif shape == "symlink-loop":
        tree.symlink_to(tree)
    elif shape == "through-a-missing-directory":
        return os.path.join(str(root), "nothing", "..")  # resolve() would turn it into ``root``
    elif shape.startswith("mode-"):
        tree.mkdir()
        tree.chmod(int(shape[5:], 8))
    return str(tree)


SHAPES = ["missing", "file", "dangling-link", "symlink-loop", "through-a-missing-directory", "long-name",
          pytest.param("mode-600", marks=needs_modes), pytest.param("mode-300", marks=needs_modes)]


@pytest.fixture
def bad_tree(tmp_path, request):
    yield _bad_tree(tmp_path, request.param)
    tree = tmp_path / "tree"
    if request.param.startswith("mode-"):
        tree.chmod(0o700)


@pytest.mark.parametrize("bad_tree", SHAPES, indirect=True)
def test_a_repo_root_that_cannot_be_used_is_refused_before_any_arm(project, bad_tree):
    _refused(project, f"--repo-root {bad_tree} is not a directory", "--repo-root", bad_tree)


@pytest.mark.parametrize("bad_tree", SHAPES, indirect=True)
def test_a_task_repo_root_that_cannot_be_used_is_refused_before_any_arm(project, bad_tree):
    project.declare(bad_tree)
    _refused(project, f"explore task {project.task}: repo_root: {bad_tree} is not a directory")


def test_a_given_repo_root_is_checked_when_every_task_names_its_own_tree(project):
    project.declare(".")
    missing = project.root / "nothing"
    _refused(project, f"--repo-root {missing} is not a directory", "--repo-root", str(missing))


@pytest.mark.parametrize("flag", ["--repo-root", "--tasks-root"])
def test_an_empty_root_is_refused_instead_of_the_default(project, monkeypatch, flag):
    import dokimi.explore.tasks as tasks_mod

    monkeypatch.setattr(tasks_mod, "EXPLORE_TASKS_ROOT", project.tasks)  # an installed package bundles none
    _refused(project, f"{flag} is empty", flag, "")


def test_an_empty_task_repo_root_is_refused(project):
    project.declare("")
    _refused(project, f"explore task {project.task}: repo_root: is empty")


def test_a_task_repo_root_with_a_nul_names_the_task_file(project):
    project.declare("a\0b")
    _refused(project, f"Explore task {project.task} repo_root holds a NUL character")


@pytest.fixture
def raising_loop(project, monkeypatch):
    """A symlink loop whose ``resolve()`` raises ``RuntimeError``, as it does before Python 3.13, on any version."""
    loop = project.root / "loop"
    loop.symlink_to(loop)
    real = Path.resolve

    def resolve(self, strict=False):
        if self.name == "loop":
            raise RuntimeError(f"Symlink loop from '{self}'")
        return real(self, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    return loop


def test_a_symlink_loop_given_as_repo_root_is_refused_where_resolve_raises_on_it(project, raising_loop):
    _refused(project, f"--repo-root {raising_loop} is not a directory", "--repo-root", str(raising_loop))


def test_a_symlink_loop_a_task_names_is_refused_where_resolve_raises_on_it(project, raising_loop):
    project.declare("../loop")
    _refused(project, f"explore task {project.task}: repo_root: ../loop is not a directory")


@pytest.mark.parametrize("declared", [None, "../loop"], ids=["flag", "task"])
def test_a_task_over_a_loop_loads_with_the_path_as_written(project, raising_loop, declared):
    from dokimi.explore.tasks import task_from_data

    data = {"id": "t", "query": "q", "references": [{"path": "a.py"}], "repo_root": declared}
    task = task_from_data(data, project.task, default_repo_root=raising_loop)
    assert task.repo_root == (raising_loop if declared is None else project.tasks / declared)


def test_a_good_tree_runs_the_arm(project):
    tree = project.root / "tree"
    tree.mkdir()
    outcome = project.explore("--repo-root", str(tree))
    assert outcome.code == 0
    assert project.marker.exists()


def test_a_relative_task_repo_root_is_read_from_the_task_file(project, monkeypatch):
    (project.root / "tree").mkdir()
    project.declare("../tree")
    elsewhere = project.root / "elsewhere" / "deeper"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    assert project.explore().code == 0
    assert project.marker.exists()


def test_the_default_tree_is_not_checked(project, monkeypatch):
    import dokimi.explore.tasks as tasks_mod

    monkeypatch.setattr(tasks_mod, "REPO_ROOT", project.root / "absent")
    assert project.explore(arm="empty").code == 0


def test_an_arm_that_cannot_start_stays_a_failed_row(project):
    outcome = project.explore("--repo-root", str(project.root), arm="command:no-such-explorer-2395")
    assert outcome.code == 0
    assert "command:no-such-explorer-2395: n=1 file_f1=0.000" in outcome.out


def test_listing_tasks_reads_no_tree(project, capsys):
    project.declare("no-such-tree")
    outcome = _run("eval", "tasks", "list", "--format", "localization", "--tasks-root", str(project.tasks))
    assert outcome.code == 0
    assert "t\tunknown\t1 ref(s)" in outcome.out
