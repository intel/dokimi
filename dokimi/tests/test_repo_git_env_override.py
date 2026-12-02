# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repository evaluation commands ignore a caller's repository overrides."""

from __future__ import annotations

import pytest

from dokimi.repos import arms, load_manifest, source, suite, workspace
from repo_eval_fixture import git, make_repo, write

_OVERRIDES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")


@pytest.fixture
def repositories(tmp_path, monkeypatch):
    # Fixture Git commands must only write to the repositories created here.
    for key in _OVERRIDES:
        monkeypatch.delenv(key, raising=False)
    cache, other = tmp_path / "cache", tmp_path / "other"
    for root, text in ((cache, "cache"), (other, "unrelated")):
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        write(root, "a.txt", text)
        git(root, "add", "a.txt")
        git(root, "commit", "-qm", f"{text} repository")
    return cache, other


@pytest.mark.parametrize("override", _OVERRIDES)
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


@pytest.mark.parametrize("abbreviated", [False, True])
def test_remote_task_base_is_fetched_into_the_named_cache(repositories, tmp_path, monkeypatch, abbreviated):
    origin, other = repositories
    cache = tmp_path / "bare-cache"
    git(tmp_path, "clone", "-q", "--bare", str(origin), str(cache))
    write(origin, "a.txt", "new task base")
    git(origin, "commit", "-qam", "new task base")
    base = git(origin, "rev-parse", "HEAD")
    revision = base[:12] if abbreviated else base
    with pytest.raises(source.SourceError):
        source.resolve_rev(cache, revision)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    remote = source.RepoSource(location=origin.as_uri(), rev=None, remote=True)
    assert suite._resolve_base(remote, cache, revision) == base


def test_arm_pin_reads_the_named_repository(repositories, monkeypatch):
    cache, other = repositories
    cache_sha = git(cache, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert workspace.pin_arm(workspace.parse_arm("guidance:rev:HEAD"), cache).rev_sha == cache_sha


def test_prepare_workspace_reads_the_named_task_base(repositories, tmp_path, monkeypatch):
    _, other = repositories
    root, base = make_repo(tmp_path)
    tree = source.open_source(source.RepoSource.parse(f"{root}@HEAD"))
    manifest = load_manifest(tree, ".agent-eval/repo-eval.yaml")
    task, = workspace.load_tasks(root / ".agent-eval", manifest, ["fix_add"])
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    run_dir = tmp_path / "run"
    meta = workspace.prepare_workspace(root / ".git", manifest, task, "guidance:raw", run_dir)
    assert meta["base_sha"] == base
    assert "a - b" in (run_dir / "workspace/src/calc.py").read_text(encoding="utf-8")


def test_pinned_local_source_reads_its_own_commit_and_files(repositories, monkeypatch):
    cache, other = repositories
    expected = git(cache, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    tree = source.open_source(source.RepoSource.parse(f"{cache}@HEAD"))
    assert isinstance(tree, source.GitTree)
    assert tree.sha == expected
    assert tree.files() == ["a.txt"]
    assert tree.read_text("a.txt") == "cache"
    assert tree.read_many(["a.txt"]) == {"a.txt": "cache"}


def test_remote_suite_checkout_fetches_into_its_own_cache(repositories, tmp_path, monkeypatch):
    origin, other = repositories
    cache_dir = tmp_path / "remote-caches"
    remote = source.RepoSource.parse(f"{origin.as_uri()}@main")
    old = git(origin, "rev-parse", "HEAD")
    assert isinstance(suite._checkout(remote, cache_dir), tuple)
    write(origin, "a.txt", "updated")
    git(origin, "commit", "-qam", "update pin")
    current = git(origin, "rev-parse", "HEAD")
    assert current != old
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    checkout = suite._checkout(remote, cache_dir)
    assert isinstance(checkout, tuple), checkout
    assert checkout[1] == current


def test_shallow_check_reads_the_named_clone(repositories, tmp_path, monkeypatch):
    origin, other = repositories
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", origin.as_uri(), str(shallow))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert source.is_shallow(shallow)


def test_arm_preflight_reads_skills_from_the_named_base(repositories, monkeypatch):
    cache, other = repositories
    skill = ".claude/skills/example/SKILL.md"
    write(cache, skill, "# Example skill\n")
    git(cache, "add", skill)
    git(cache, "commit", "-qm", "track example skill")
    base = git(cache, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert arms._base_skill_files(cache, base) == ([skill], [])
