# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""docker_solver._rmtree removes a kept agent tree the agent made unlistable (#1511)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

import dokimi.harnesses.agent_sandbox as sandbox
from dokimi.harnesses import docker_solver

_NOT_ROOT = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root lists a mode 111 directory")
_CAN_UNLOCK = pytest.mark.skipif(not sandbox._can_unlock(), reason="the repair needs O_NOFOLLOW, O_DIRECTORY and /proc/self/fd")


def _tree(base: Path, mode: int, *, nested: bool) -> Path:
    work = base / "work"
    (work / "sub" / "deep").mkdir(parents=True)
    (work / "sub" / "a.txt").write_text("old a", encoding="utf-8")
    (work / "sub" / "deep" / "b.txt").write_text("old b", encoding="utf-8")
    if nested:
        (work / "sub" / "deep").chmod(mode)
    (work / "sub").chmod(mode)
    return work


def _unlock(work: Path) -> None:
    for sub in (work / "sub", work / "sub" / "deep"):
        if sub.exists():
            sub.chmod(0o700)


@_NOT_ROOT
@_CAN_UNLOCK
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("mode", [0o111, 0o555, 0o000])
def test_rmtree_removes_a_tree_with_an_unlistable_directory(tmp_path, mode, nested):
    work = _tree(tmp_path, mode, nested=nested)
    try:
        docker_solver._rmtree(work)
        assert not work.exists()
    finally:
        if work.exists():
            _unlock(work)


@_NOT_ROOT
@_CAN_UNLOCK
def test_the_new_tree_copied_after_rmtree_holds_only_the_new_files(tmp_path):
    """#1511: a kept tree that stayed made ``copytree`` fail with ``FileExistsError``, so the old snapshot was kept."""
    work = _tree(tmp_path, 0o111, nested=True)
    fresh = tmp_path / "fresh"
    (fresh / "sub").mkdir(parents=True)
    (fresh / "sub" / "new.txt").write_text("new", encoding="utf-8")
    try:
        docker_solver._rmtree(work)
        shutil.copytree(fresh, work, symlinks=True)
        found = sorted(str(p.relative_to(work)) for p in work.rglob("*"))
        assert found == ["sub", os.path.join("sub", "new.txt")]
    finally:
        if work.exists():
            _unlock(work)


@_NOT_ROOT
@_CAN_UNLOCK
def test_rmtree_leaves_the_target_of_a_link_out_of_the_tree_alone(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k", encoding="utf-8")
    outside.chmod(0o555)
    work = _tree(tmp_path, 0o111, nested=False)
    (work / "link").symlink_to(outside, target_is_directory=True)
    try:
        docker_solver._rmtree(work)
        assert not work.exists()
        assert (outside.stat().st_mode & 0o777) == 0o555
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "k"
    finally:
        outside.chmod(0o700)
        if work.exists():
            _unlock(work)


@_NOT_ROOT
@_CAN_UNLOCK
def test_rmtree_closes_the_descriptors_it_opens(tmp_path):
    work = _tree(tmp_path, 0o111, nested=True)
    before = set(os.listdir("/proc/self/fd"))
    try:
        docker_solver._rmtree(work)
        assert not work.exists()
        assert set(os.listdir("/proc/self/fd")) == before
    finally:
        if work.exists():
            _unlock(work)


def test_rmtree_of_a_path_that_does_not_exist_is_no_error_and_no_warning(tmp_path, caplog):
    with caplog.at_level("WARNING", logger=sandbox._LOG.name):
        docker_solver._rmtree(tmp_path / "absent")
    assert not [r for r in caplog.records if r.name == sandbox._LOG.name]


def test_rmtree_of_a_dangling_link_logs_that_it_stayed(tmp_path, caplog):
    link = tmp_path / "work"
    link.symlink_to(tmp_path / "nowhere")
    with caplog.at_level("WARNING", logger=sandbox._LOG.name):
        docker_solver._rmtree(link)
    assert link.is_symlink()
    (record,) = [r for r in caplog.records if r.name == sandbox._LOG.name]
    assert str(link) in record.getMessage()


def test_rmtree_that_cannot_remove_the_tree_logs_its_path_and_does_not_raise(tmp_path, monkeypatch, caplog):
    work = _tree(tmp_path, 0o700, nested=False)

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with caplog.at_level("WARNING", logger=sandbox._LOG.name):
        docker_solver._rmtree(work)
    monkeypatch.undo()
    assert work.exists()
    (record,) = [r for r in caplog.records if r.name == sandbox._LOG.name]
    assert str(work) in record.getMessage() and "Permission denied" in record.getMessage()


@_NOT_ROOT
def test_rmtree_without_the_repair_keeps_plain_removal_and_logs_what_stayed(tmp_path, monkeypatch, caplog):
    real_isdir = os.path.isdir
    monkeypatch.setattr(sandbox.os.path, "isdir", lambda p: False if p == "/proc/self/fd" else real_isdir(p))
    assert not sandbox._can_unlock()
    work = _tree(tmp_path, 0o111, nested=False)
    try:
        with caplog.at_level("WARNING", logger=sandbox._LOG.name):
            docker_solver._rmtree(work)
        assert work.exists()
    finally:
        monkeypatch.undo()
        _unlock(work)
    (record,) = [r for r in caplog.records if r.name == sandbox._LOG.name]
    assert str(work) in record.getMessage()


def test_rmtree_removes_the_rest_when_a_child_vanishes_meanwhile(tmp_path, monkeypatch, caplog):
    """Python 3.11 and 3.12 stop ``rmtree`` at a child someone else removed after the listing; 3.13+ skip it."""
    work = _tree(tmp_path, 0o700, nested=False)
    real_unlink = os.unlink

    def vanish_first(name, *args, **kwargs):
        if os.path.basename(os.fspath(name)) == "a.txt":
            real_unlink(name, *args, **kwargs)  # gone between the listing and the unlink
        return real_unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", vanish_first)
    with caplog.at_level("WARNING", logger=sandbox._LOG.name):
        docker_solver._rmtree(work)
    monkeypatch.undo()
    assert not os.path.lexists(work)
    assert not [r for r in caplog.records if r.name == sandbox._LOG.name]
