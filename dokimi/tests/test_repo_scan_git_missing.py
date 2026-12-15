# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo scan` of a directory when git is not on PATH (#1953): a plain directory is walked, a working tree is refused."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _run(tmp_path: Path, *argv: str, group: str = "repo") -> subprocess.CompletedProcess:
    """`<group> <argv>` in a child whose PATH is an empty directory (so there is no git)."""
    empty = tmp_path / "empty-path"
    empty.mkdir(exist_ok=True)
    return subprocess.run([sys.executable, "cli.py", group, *argv], capture_output=True, text=True, cwd=PACKAGE_DIR,
                          env={**os.environ, "PATH": str(empty)}, timeout=60)


def _scan(tmp_path: Path, root: Path, *flags: str) -> subprocess.CompletedProcess:
    return _run(tmp_path, "scan", str(root), *flags)


def _tree(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "CLAUDE.md").write_text("Run `src/real.py`.\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src/real.py").write_text("x = 1\n", encoding="utf-8")
    (root / ".gitignore").write_text("secret.md\n", encoding="utf-8")
    (root / "secret.md").write_text("Run `src/never_read.py`.\n", encoding="utf-8")
    return root


MANIFEST = "schema: repo_manifest.v1\nid: t\nguidance:\n  globs: [CLAUDE.md]\n"


def _refused(done: subprocess.CompletedProcess, root: Path) -> None:
    assert done.returncode == 2
    assert done.stderr.strip().count("\n") == 0
    assert f"{root.resolve()} is inside a git working tree but git was not found on PATH" in done.stderr
    assert "Traceback" not in done.stderr


def test_a_plain_directory_is_walked_when_git_is_missing(tmp_path):
    root = _tree(tmp_path / "plain")
    assert not any(os.path.lexists(d / ".git") for d in root.resolve().parents), "tmp_path sits inside a repository"
    done = _scan(tmp_path, root, "--json")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["data"]["files"] == ["CLAUDE.md"]


def test_a_directory_with_a_git_directory_is_refused_not_walked(tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    _refused(_scan(tmp_path, root), root)


def test_a_plain_subdirectory_of_a_working_tree_is_refused(tmp_path):
    outer = _tree(tmp_path / "repo")
    (outer / ".git").mkdir()
    sub = _tree(outer / "pkg")
    _refused(_scan(tmp_path, sub), sub)


def test_a_git_file_is_refused_as_a_directory_is(tmp_path):
    root = _tree(tmp_path / "worktree")
    (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/w\n", encoding="utf-8")
    _refused(_scan(tmp_path, root), root)


def test_a_manifest_file_beside_a_working_tree_is_refused(tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    manifest = tmp_path / "m.yaml"
    manifest.write_text(MANIFEST, encoding="utf-8")
    _refused(_scan(tmp_path, root, "--manifest-file", str(manifest)), root)


def test_a_manifest_in_the_working_tree_is_refused(tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    (root / "repo-eval.yaml").write_text(MANIFEST, encoding="utf-8")
    _refused(_scan(tmp_path, root, "--manifest", "repo-eval.yaml"), root)


def test_no_git_work_tree_answers_false_without_a_git_entry_and_refuses_with_one(tmp_path):
    from dokimi.repos.source_errors import SourceArgumentError, no_git_work_tree

    plain = tmp_path / "plain"
    plain.mkdir()
    assert not any(os.path.lexists(d / ".git") for d in plain.resolve().parents), "tmp_path sits inside a repository"
    assert no_git_work_tree(plain.resolve()) is False
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    with pytest.raises(SourceArgumentError, match="is inside a git working tree but git was not found on PATH"):
        no_git_work_tree(plain.resolve())


def test_a_git_that_cannot_be_started_is_told_apart_by_its_cause(tmp_path, monkeypatch):
    from dokimi.repos import source
    from dokimi.repos.source_errors import GitNotFoundError

    def _boom(exc):
        def run(*args, **kwargs):
            raise exc
        return run

    monkeypatch.setattr(source.process, "git", _boom(FileNotFoundError("git")))
    with pytest.raises(GitNotFoundError):
        source._git(tmp_path, "status")
    monkeypatch.setattr(source.process, "git", _boom(PermissionError("denied")))
    with pytest.raises(source.SourceError) as caught:
        source._git(tmp_path, "status")
    assert not isinstance(caught.value, GitNotFoundError)


def test_a_work_tree_with_no_git_started_answers_false_for_a_plain_root_and_refuses_one_with_a_git_entry(
        tmp_path, monkeypatch):
    from dokimi.repos import source
    from dokimi.repos.source_errors import GitNotFoundError, SourceArgumentError

    def missing(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(source.process, "git", missing)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert not any(os.path.lexists(d / ".git") for d in plain.resolve().parents), "tmp_path sits inside a repository"
    assert source.WorkTree(plain)._inside_git_work_tree() is False
    (plain / ".git").mkdir()
    with pytest.raises(SourceArgumentError) as caught:
        source.WorkTree(plain)._inside_git_work_tree()
    assert not isinstance(caught.value, GitNotFoundError)


def test_budget_of_a_working_tree_is_refused(tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    _refused(_run(tmp_path, "budget", str(root)), root)


@pytest.mark.parametrize("argv", [
    ["tasks", "generate", "{root}", "--from", "replay", "--threads", "{prs}", "--out-dir", "{out}"],
    ["tasks", "generate", "{root}", "--from", "prs", "--prs", "{prs}", "--out-dir", "{out}"],
    ["check", "{root}", "--out-dir", "{out}"],
], ids=["replay", "prs", "check"])
def test_eval_commands_refuse_a_working_tree_as_a_usage_error(argv, tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    prs = tmp_path / "prs.json"
    prs.write_text('[{"number": 7, "reviewThreads": {"nodes": []}, "mergeCommit": null}]', encoding="utf-8")
    values = {"root": str(root), "prs": str(prs), "out": str(tmp_path / "out")}
    _refused(_run(tmp_path, *(a.format(**values) for a in argv), group="eval"), root)
