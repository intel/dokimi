# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo budget`: the reason a guidance link counted as 0 names its cause (#1331)."""

from __future__ import annotations

import errno
import os
import stat
import subprocess
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.repos import links
from dokimi.repos.budget import budget as _budget
from dokimi.repos.source import GitTree, WorkTree
from dokimi.repos.source_errors import LinkLoopError, LinkToDirectoryError, SourceArgumentError

NAMES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md")
budget = partial(_budget, claude_displaces_agents=True)


def _link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target, target_is_directory=(path.parent / target).is_dir())
    except OSError:
        pytest.skip("symlinks unavailable")


def _write(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _commit(root):
    def git(*a):
        return subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "case")
    return GitTree(root / ".git", git("rev-parse", "HEAD"))


@pytest.mark.parametrize("committed", [False, True])
def test_a_guidance_link_to_a_directory_is_named_as_such(tmp_path, committed):
    """#1331: a root AGENTS.md linked to a directory says so, not 'not found, broken link, or outside tree'."""
    _write(tmp_path, {"d/x": "hi\n"})
    _link(tmp_path / "AGENTS.md", "d")
    _link(tmp_path / "CLAUDE.md", "d")
    tree = _commit(tmp_path) if committed else WorkTree(tmp_path)
    with pytest.raises(LinkToDirectoryError):
        tree.resolve("AGENTS.md")
    warnings = budget(tree, NAMES)["warnings"]
    assert "AGENTS.md: not readable (links to a directory), counted as 0" in warnings, warnings
    assert "CLAUDE.md: not readable (links to a directory), counted as 0" in warnings, warnings


def test_a_guidance_junction_to_a_directory_is_named_as_such(tmp_path, monkeypatch):
    """#1331: a Windows junction is not a symlink, but AGENTS.md as one to a directory still says so."""
    _write(tmp_path, {"d/x": "hi\n", "AGENTS.md": ""})  # listed as a file; lstat below makes it the junction
    real_readlink, real_lstat = os.readlink, os.lstat
    junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003)
    monkeypatch.setattr(os, "lstat", lambda p, **kw: junction if Path(p).name == "AGENTS.md" else real_lstat(p, **kw))
    monkeypatch.setattr(os, "readlink", lambda p, **kw: "d" if Path(p).name == "AGENTS.md" else real_readlink(p, **kw))
    warnings = budget(WorkTree(tmp_path, files=["AGENTS.md", "d/x"]), NAMES)["warnings"]  # listed by hand, as below
    assert "AGENTS.md: not readable (links to a directory), counted as 0" in warnings, warnings


@pytest.mark.skipif(os.name != "nt", reason="a junction is Windows only")
def test_a_real_guidance_junction_to_a_directory_is_named_as_such(tmp_path):
    """#1331: the same with a junction made by Windows itself."""
    import _winapi

    _write(tmp_path, {"d/x": "hi\n"})
    _winapi.CreateJunction(str(tmp_path / "d"), str(tmp_path / "AGENTS.md"))  # type: ignore[attr-defined]  # Windows only
    # listed by hand: os.walk and git both walk a junction as a directory, AGENTS.md/x
    warnings = budget(WorkTree(tmp_path, files=["AGENTS.md", "d/x"]), NAMES)["warnings"]
    assert "AGENTS.md: not readable (links to a directory), counted as 0" in warnings, warnings


@pytest.mark.parametrize("committed", [False, True])
def test_a_nested_guidance_link_loop_is_named_as_a_loop(tmp_path, committed):
    """#1331: sub/AGENTS.md linked to itself says 'symbolic link loop', in a work tree and in a commit."""
    _write(tmp_path, {"AGENTS.md": "# rules\n"})
    _link(tmp_path / "sub" / "AGENTS.md", "AGENTS.md")
    tree = _commit(tmp_path) if committed else WorkTree(tmp_path)
    warnings = budget(tree, NAMES)["warnings"]
    assert "sub/AGENTS.md: not readable (symbolic link loop), counted as 0" in warnings, warnings


def test_a_dangling_guidance_link_keeps_the_generic_reason(tmp_path):
    """#1331: a link to nothing is still 'not found, broken link, or outside tree'."""
    _write(tmp_path, {"CLAUDE.md": "c"})
    _link(tmp_path / "AGENTS.md", "missing.md")
    warnings = budget(WorkTree(tmp_path), NAMES)["warnings"]
    assert "AGENTS.md: not readable (not found, broken link, or outside tree), counted as 0" in warnings, warnings


def test_a_link_loop_reported_as_runtime_error_is_still_named(tmp_path, monkeypatch):
    """#1331: before Python 3.13 `Path.resolve` raises RuntimeError on a loop; the reason is still 'symbolic link loop'."""
    _write(tmp_path, {"AGENTS.md": "# rules\n"})
    _link(tmp_path / "sub" / "AGENTS.md", "AGENTS.md")
    tree = WorkTree(tmp_path)
    real = type(tmp_path).resolve

    def resolve(self, *args, **kwargs):
        if self.name == "AGENTS.md" and self.parent.name == "sub":
            raise RuntimeError(f"Symlink loop from {self}")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "resolve", resolve)
    warnings = budget(tree, NAMES)["warnings"]
    assert "sub/AGENTS.md: not readable (symbolic link loop), counted as 0" in warnings, warnings


@pytest.mark.parametrize(("code", "loop"), [(errno.ELOOP, True), (errno.EACCES, False)])
def test_only_an_eloop_while_resolving_is_a_link_loop(tmp_path, monkeypatch, code, loop):
    """#1331: an OSError while walking links is a loop only for ELOOP; another one keeps its own cause."""
    _write(tmp_path, {"d/x": "hi\n"})
    _link(tmp_path / "AGENTS.md", "d/x")

    def unreadable(path):
        raise OSError(code, os.strerror(code), str(path))

    monkeypatch.setattr(links, "link_text", unreadable)
    with pytest.raises(SourceArgumentError) as err:
        WorkTree(tmp_path).resolve("AGENTS.md")
    assert isinstance(err.value, LinkLoopError) is loop, err.value


@pytest.mark.parametrize(("code", "loop"), [(errno.ELOOP, True), (errno.EACCES, False)])
def test_reading_a_link_names_only_eloop_as_a_loop(tmp_path, monkeypatch, code, loop):
    """#1331: `read_text` types an ELOOP as a loop as `resolve` does; another OSError keeps its own cause."""
    _write(tmp_path, {"d/x": "hi\n"})
    _link(tmp_path / "AGENTS.md", "d/x")

    def unreadable(path):
        raise OSError(code, os.strerror(code), str(path))

    monkeypatch.setattr(links, "link_text", unreadable)
    with pytest.raises(SourceArgumentError) as err:
        WorkTree(tmp_path).read_text("AGENTS.md")
    assert isinstance(err.value, LinkLoopError) is loop, err.value
