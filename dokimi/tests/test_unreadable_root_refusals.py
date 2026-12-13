# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`catalog check`, `skill check` and `repo skill-reach` refuse a root or work dir they cannot read (#1621).

Before Python 3.14 `Path.is_file()` under an unlistable --root raised PermissionError out of the scan (exit 5,
a traceback); from 3.14 it returned False and the scan went on. The refusal is the same on both.
`check_ancestors` raised the same error when a parent of the --work-dir could not be searched.
"""

from __future__ import annotations

import pytest

from dokimi import cli
from tests.cli_faults import MODES_ENFORCED
from tests.cli_refusal import refusal

pytestmark = pytest.mark.skipif(not MODES_ENFORCED, reason="mode bits are not enforced here (root, or a file system without them)")


@pytest.fixture(params=[0, 0o400], ids=["no-access", "read-without-search"])
def unreadable_root(tmp_path, request):
    root = tmp_path / "root"
    root.mkdir()
    (root / "skills.yaml").write_text("skills: []\n", encoding="utf-8")
    root.chmod(request.param)
    try:
        yield root
    finally:
        root.chmod(0o700)


@pytest.mark.parametrize("argv_for", [
    pytest.param(lambda root: ["catalog", "check", "--root", str(root)], id="catalog-check"),
    pytest.param(lambda root: ["skill", "check", "alpha", "--root", str(root)], id="skill-check"),
])
def test_a_root_that_cannot_be_listed_is_refused_with_exit_2_naming_it(unreadable_root, argv_for):
    with refusal() as out:
        args = cli.parse_args(argv_for(unreadable_root))
        args.func(args)
    assert out.code == 2
    assert out.err.startswith(f"Error: cannot read --root {unreadable_root}: ")
    assert "Traceback" not in out.err


def test_a_skills_yaml_that_cannot_be_read_in_a_readable_root_is_named(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "skills.yaml").symlink_to("skills.yaml")  # a loop: ELOOP, not a permission error
    with refusal() as out:
        args = cli.parse_args(["catalog", "check", "--root", str(root)])
        args.func(args)
    assert out.code == 2 and out.err.startswith(f"Error: cannot read {root / 'skills.yaml'}: ")
    assert "--root" not in out.err and "Traceback" not in out.err


@pytest.fixture
def sealed_work_dir(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    work.chmod(0)
    try:
        yield work
    finally:
        work.chmod(0o700)


@pytest.mark.parametrize("flags", [["--dry-run"], []], ids=["dry-run", "run"])
def test_skill_reach_refuses_a_work_dir_it_cannot_search_naming_it(sealed_work_dir, flags):
    with refusal() as out:
        args = cli.parse_args(["repo", "skill-reach", "--model", "m", *flags, "--work-dir", str(sealed_work_dir)])
        args.func(args)
    assert out.code == 2 and "Traceback" not in out.err
    assert f"cannot check {sealed_work_dir.resolve()} for guidance files above the workspace" in out.err


def test_the_ancestor_guard_names_a_parent_it_cannot_search(tmp_path):
    from dokimi.repos.reach import ReachError, check_ancestors

    sealed = tmp_path / "sealed"
    (sealed / "w").mkdir(parents=True)
    workspace = (sealed / "w").resolve()
    sealed.chmod(0)
    try:
        with pytest.raises(ReachError, match="cannot check") as err:
            check_ancestors(workspace)
    finally:
        sealed.chmod(0o700)
    assert str(sealed.resolve()) in str(err.value) and "use a --work-dir" in str(err.value)


def test_the_ancestor_guard_does_not_read_a_permission_error_as_absent(tmp_path, monkeypatch):
    from pathlib import Path

    from dokimi.repos.reach import ReachError, check_ancestors

    def exists_as_python_3_14(self, **kwargs):  # Path.exists() there returns False for every OSError
        try:
            self.stat()
        except OSError:
            return False
        return True

    monkeypatch.setattr(Path, "exists", exists_as_python_3_14)
    sealed = tmp_path / "sealed"
    (sealed / "w").mkdir(parents=True)
    workspace = (sealed / "w").resolve()
    sealed.chmod(0)
    try:
        with pytest.raises(ReachError, match="cannot check"):
            check_ancestors(workspace)
    finally:
        sealed.chmod(0o700)


def test_the_ancestor_guard_names_a_workspace_it_cannot_resolve(tmp_path, monkeypatch):
    from pathlib import Path

    from dokimi.repos.reach import ReachError, check_ancestors

    def cannot_resolve(self, strict=False):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(Path, "resolve", cannot_resolve)
    with pytest.raises(ReachError, match=f"cannot check {tmp_path / 'w'} for guidance files") as err:
        check_ancestors(tmp_path / "w")
    assert "Input/output error" in str(err.value)


def test_a_readable_root_is_still_scanned(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with refusal() as out:
        args = cli.parse_args(["catalog", "check", "--root", str(root)])
        args.func(args)
    assert out.code == 1 and "no SKILL.md found" in out.err
