# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repository evaluation commands ignore a caller's repository overrides."""

from __future__ import annotations

import pytest

from dokimi.repos import source, suite, workspace
from repo_eval_fixture import git, write


@pytest.fixture
def repositories(tmp_path):
    cache, other = tmp_path / "cache", tmp_path / "other"
    for root, text in ((cache, "cache"), (other, "unrelated")):
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        write(root, "a.txt", text)
        git(root, "add", "a.txt")
        git(root, "commit", "-qm", f"{text} repository")
    return cache, other


@pytest.mark.parametrize("override", ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"])
def test_workspace_git_calls_ignore_an_inherited_repository_override(repositories, monkeypatch, override):
    cache, other = repositories
    cache_sha, other_sha = git(cache, "rev-parse", "HEAD"), git(other, "rev-parse", "HEAD")
    assert cache_sha != other_sha
    paths = {"GIT_DIR": other / ".git", "GIT_WORK_TREE": other, "GIT_COMMON_DIR": other / ".git",
             "GIT_INDEX_FILE": other / ".git" / "index"}
    monkeypatch.setenv(override, str(paths[override]))
    command = ["git", "-C", str(cache)]
    assert workspace._run([*command, "rev-parse", "HEAD"]).strip() == cache_sha
    assert workspace._run([*command, "status", "--porcelain"]) == ""
    assert workspace._has_commit(cache, cache_sha)
    assert not workspace._has_commit(cache, other_sha)


def test_the_task_base_lookup_ignores_an_inherited_repository_override(repositories, monkeypatch):
    cache, other = repositories
    cache_sha = git(cache, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    local = source.RepoSource(location=str(cache), rev=None, remote=False)
    assert suite._resolve_base(local, cache, "HEAD") == cache_sha
