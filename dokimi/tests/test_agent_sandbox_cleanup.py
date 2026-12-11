# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""AgentWorkspace.cleanup removes a work tree the agent made unlistable (#1385)."""

from __future__ import annotations

import os
import shutil

import pytest

import dokimi.harnesses.agent_sandbox as sandbox
from dokimi.harnesses.agent_sandbox import AgentWorkspace

_NOT_ROOT = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root lists a mode 111 directory")


_CAN_UNLOCK = pytest.mark.skipif(not sandbox._can_unlock(), reason="the repair needs O_NOFOLLOW, O_DIRECTORY and /proc/self/fd")


@pytest.fixture(autouse=True)
def _scratch_under_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox.tempfile, "tempdir", str(tmp_path))


@_NOT_ROOT
@_CAN_UNLOCK
@pytest.mark.parametrize("mode", [0o111, 0o555, 0o000])
def test_cleanup_removes_a_tree_with_a_directory_the_agent_made_unlistable(mode):
    """#1385: cleanup made the directory searchable and writable again, nested ones too."""
    ws = AgentWorkspace.create()
    (ws.work / "sub" / "deep").mkdir(parents=True)
    (ws.work / "sub" / "a.txt").write_text("a", encoding="utf-8")
    (ws.work / "sub" / "deep" / "b.txt").write_text("b", encoding="utf-8")
    (ws.work / "sub" / "deep").chmod(mode)
    (ws.work / "sub").chmod(mode)
    try:
        ws.cleanup()
        assert not ws.root.exists()
        ws.cleanup()  # a second call, with the root gone, is no error
    finally:
        if ws.root.exists():
            (ws.work / "sub").chmod(0o700)
            (ws.work / "sub" / "deep").chmod(0o700)
            shutil.rmtree(ws.root)


def test_cleanup_does_not_change_the_mode_of_a_directory_a_link_points_to(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k", encoding="utf-8")
    outside.chmod(0o555)
    ws = AgentWorkspace.create()
    (ws.work / "link").symlink_to(outside, target_is_directory=True)
    try:
        ws.cleanup()
        assert not ws.root.exists()
        assert (outside.stat().st_mode & 0o777) == 0o555
        assert (outside / "keep.txt").exists()
    finally:
        outside.chmod(0o700)


@_CAN_UNLOCK
def test_cleanup_does_not_change_a_directory_swapped_for_a_link_after_it_was_listed(monkeypatch):
    """A subprocess that still writes can replace a listed directory with a link: the mode change must not follow it."""
    ws = AgentWorkspace.create()
    outside = ws.root.parent / f"{ws.root.name}-outside"
    outside.mkdir()
    outside.chmod(0o555)
    (ws.work / "sub").mkdir()
    (ws.work / "after").mkdir()
    (ws.work / "after").chmod(0o000)
    real_open = sandbox._open_searchable

    def swap_then_open(name, dir_fd):
        if name == "sub":
            os.rmdir(ws.work / "sub")
            (ws.work / "sub").symlink_to(outside, target_is_directory=True)
        return real_open(name, dir_fd)

    monkeypatch.setattr(sandbox, "_open_searchable", swap_then_open)
    try:
        ws.cleanup()
        assert not ws.root.exists()  # the walk went on to the sibling after the refused link
        assert (outside.stat().st_mode & 0o777) == 0o555
    finally:
        outside.chmod(0o700)
        outside.rmdir()


def test_cleanup_on_a_platform_without_descriptor_walks_still_removes_the_tree(monkeypatch):
    """Windows has no O_NOFOLLOW or O_DIRECTORY: cleanup skips the mode repair and removes the tree as before."""
    ws = AgentWorkspace.create()
    (ws.work / "sub").mkdir()
    (ws.work / "sub" / "a.txt").write_text("a", encoding="utf-8")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.delattr(os, "O_DIRECTORY", raising=False)
    try:
        ws.cleanup()
        assert not ws.root.exists()
        ws.cleanup()
    finally:
        monkeypatch.undo()
        if ws.root.exists():
            shutil.rmtree(ws.root)


@_NOT_ROOT
def test_cleanup_without_procfs_skips_the_repair_and_logs_the_tree_it_could_not_remove(monkeypatch, caplog):
    """No /proc/self/fd (macOS, a container without procfs): no repair, no error, and the warning names what stayed."""
    real_isdir = os.path.isdir
    monkeypatch.setattr(sandbox.os.path, "isdir", lambda p: False if p == "/proc/self/fd" else real_isdir(p))
    assert not sandbox._can_unlock()
    ws = AgentWorkspace.create()
    (ws.work / "sub").mkdir()
    (ws.work / "sub" / "a.txt").write_text("a", encoding="utf-8")
    (ws.work / "sub").chmod(0o111)
    try:
        with caplog.at_level("WARNING", logger=sandbox._LOG.name):
            ws.cleanup()
        assert ws.root.exists()
    finally:
        monkeypatch.undo()
        (ws.work / "sub").chmod(0o700)
        shutil.rmtree(ws.root)
    (record,) = [r for r in caplog.records if r.name == sandbox._LOG.name]
    assert str(ws.root) in record.getMessage()


def test_cleanup_removes_a_read_only_file_where_the_delete_of_it_is_refused(monkeypatch):
    """Windows refuses to delete a read-only file (git's objects): rmtree reports it, and cleanup retries it writable."""
    ws = AgentWorkspace.create()
    (ws.work / "objects").mkdir()
    victim = ws.work / "objects" / "ab12"
    victim.write_text("x", encoding="utf-8")
    victim.chmod(0o444)
    real_rmtree = shutil.rmtree

    def windows_rmtree(path, **kwargs):
        hook = kwargs.get("onexc") or kwargs["onerror"]
        refused = PermissionError(13, "Permission denied", str(victim))
        info = refused if "onexc" in kwargs else (PermissionError, refused, None)
        if not victim.stat().st_mode & 0o200:
            hook(os.unlink, str(victim), info)
        if not victim.exists() or victim.stat().st_mode & 0o200:  # else still read-only: the tree stays, as on Windows
            real_rmtree(path, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", windows_rmtree)
    try:
        ws.cleanup()
        assert not ws.root.exists()
    finally:
        monkeypatch.undo()
        if ws.root.exists():
            shutil.rmtree(ws.root)


def test_cleanup_that_cannot_remove_the_tree_logs_its_path_and_does_not_raise(monkeypatch, caplog):
    ws = AgentWorkspace.create()

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(shutil, "rmtree", refuse)
    try:
        with caplog.at_level("WARNING", logger=sandbox._LOG.name):
            ws.cleanup()
    finally:
        monkeypatch.undo()
        shutil.rmtree(ws.root)
    (record,) = [r for r in caplog.records if r.name == sandbox._LOG.name]
    assert str(ws.root) in record.getMessage() and "Permission denied" in record.getMessage()
