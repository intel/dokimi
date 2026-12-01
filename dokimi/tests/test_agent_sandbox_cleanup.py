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


@pytest.fixture(autouse=True)
def _scratch_under_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox.tempfile, "tempdir", str(tmp_path))


@_NOT_ROOT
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
