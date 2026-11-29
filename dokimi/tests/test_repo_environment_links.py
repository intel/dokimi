# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo inspect`` and instruction files that are links the tree cannot follow (#1329)."""

from __future__ import annotations

import pytest

from dokimi.repos.environment import inspect_repo
from dokimi.repos.source import GitTree, WorkTree
from tests.test_repo_environment import _repo



@pytest.mark.parametrize("kind", ["work", "git"])
@pytest.mark.parametrize("links", [{"AGENTS.md": "AGENTS.md"}, {"AGENTS.md": "B.md", "B.md": "AGENTS.md"}, {"AGENTS.md": "nothing.md"}])
def test_nested_instruction_link_that_cannot_be_followed_is_not_counted(tmp_path, kind, links):
    """#1329: a nested ``sub/AGENTS.md`` that loops or dangles is no instruction file; a finding names it."""
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    try:
        for name, target in links.items():
            (root / "sub" / name).symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    sha = _repo(root, {"AGENTS.md": "# rules\n"})
    rep = inspect_repo(WorkTree(root) if kind == "work" else GitTree(root, sha))
    assert [i["path"] for i in rep["instructions"]] == ["AGENTS.md"]
    found = [f for f in rep["findings"] if f["rule"] == "instructions.unusable"]
    assert [f["path"] for f in found] == ["sub/AGENTS.md"] and found[0]["severity"] == "warning"
