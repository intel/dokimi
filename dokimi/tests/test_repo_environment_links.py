# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo inspect`` and instruction files that are links the tree cannot follow (#1329)."""

from __future__ import annotations

import pytest

from dokimi.repos.environment import inspect_repo
from dokimi.repos.source import GitTree, WorkTree
from tests.test_repo_environment import _repo


@pytest.mark.parametrize("kind", ["work", "git"])
@pytest.mark.parametrize("where, links", [
    ("sub", {"AGENTS.md": "AGENTS.md"}),
    ("sub", {"AGENTS.md": "B.md", "B.md": "AGENTS.md"}),
    ("sub", {"AGENTS.md": "nothing.md"}),
    ("sub", {"AGENTS.md": "d"}),
    ("sub", {"AGENTS.md": "../../x.md"}),
])
def test_nested_instruction_link_that_cannot_be_followed_is_not_counted(tmp_path, kind, where, links):
    """#1329: a nested ``sub/AGENTS.md`` that loops, dangles, escapes or names a directory is no instruction file."""
    root = tmp_path / "repo"
    (root / where).mkdir(parents=True)
    try:
        for name, target in links.items():
            (root / where / name).symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    sha = _repo(root, {"AGENTS.md": "# rules\n", "sub/d/f.md": "x\n"})
    rep = inspect_repo(WorkTree(root) if kind == "work" else GitTree(root, sha))
    assert [i["path"] for i in rep["instructions"]] == ["AGENTS.md"]
    found = [f for f in rep["findings"] if f["rule"] == "instructions.unusable"]
    assert [f["path"] for f in found] == ["sub/AGENTS.md"]
    assert found[0]["severity"] == "warning"
    assert found[0]["why"].startswith("not counted as an instruction file: ")


@pytest.mark.parametrize("kind", ["work", "git"])
def test_root_instruction_link_that_cannot_be_followed_is_unusable_and_missing(tmp_path, kind):
    root = tmp_path / "repo"
    root.mkdir()
    try:
        (root / "AGENTS.md").symlink_to("nothing.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    sha = _repo(root, {"README.md": "x\n"})
    rep = inspect_repo(WorkTree(root) if kind == "work" else GitTree(root, sha))
    assert rep["instructions"] == []
    assert sorted(f["rule"] for f in rep["findings"] if f["rule"].startswith("instructions.")) == [
        "instructions.missing", "instructions.unusable"]
