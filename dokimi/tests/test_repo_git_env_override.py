# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The workspace's git calls ignore a caller's repository overrides (repos/workspace.py)."""

from __future__ import annotations

import os
import subprocess

from dokimi.repos import workspace


def test_workspace_git_calls_ignore_an_inherited_repository_override(tmp_path, monkeypatch):
    """A caller's GIT_DIR (or GIT_WORK_TREE, GIT_COMMON_DIR, GIT_INDEX_FILE) must not point the
    workspace's ``git -C <cache>`` calls at another repository: they read and check that cache."""
    git_env = {"PATH": os.environ["PATH"], "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=git_env, check=True, capture_output=True,
                              text=True).stdout.strip()

    cache, other = tmp_path / "cache", tmp_path / "other"
    for root, text in ((cache, "cache"), (other, "other")):
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        (root / "a.txt").write_text(text)
        git(root, "add", "a.txt")
        git(root, "commit", "-q", "-m", f"{text} repo")
    cache_sha, other_sha = git(cache, "rev-parse", "HEAD"), git(other, "rev-parse", "HEAD")
    assert cache_sha != other_sha

    overrides = {"GIT_DIR": other / ".git", "GIT_WORK_TREE": other, "GIT_COMMON_DIR": other / ".git",
                 "GIT_INDEX_FILE": other / ".git" / "index"}
    for name, value in overrides.items():
        monkeypatch.setenv(name, str(value))
        assert workspace._run(["git", "-C", str(cache), "rev-parse", "HEAD"]).strip() == cache_sha, name
        assert workspace._has_commit(cache, cache_sha), name
        assert not workspace._has_commit(cache, other_sha), name  # the other repository's commit is not here
        monkeypatch.delenv(name)



def test_the_task_base_lookup_ignores_an_inherited_repository_override(tmp_path, monkeypatch):
    """A task base is resolved in the cache alone: a caller's GIT_DIR must not answer for another repository.
    Reverting the unpinned env at the suite's base lookup (repos/suite.py) makes this fail."""
    from dokimi import process
    from dokimi.repos import source, suite

    git_env = {"PATH": os.environ["PATH"], "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=git_env, check=True, capture_output=True,
                              text=True).stdout.strip()

    cache, other = tmp_path / "cache", tmp_path / "other"
    for root, text in ((cache, "cache"), (other, "other")):
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        (root / "a.txt").write_text(text)
        git(root, "add", "a.txt")
        git(root, "commit", "-q", "-m", f"{text} repo")
    cache_sha = git(cache, "rev-parse", "HEAD")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    local = source.RepoSource(location=str(cache), rev=None, remote=False)
    assert suite._resolve_base(local, cache, "HEAD") == cache_sha
    assert source.resolve_rev(cache, "HEAD", env=process.git_env_unpinned()) == cache_sha
