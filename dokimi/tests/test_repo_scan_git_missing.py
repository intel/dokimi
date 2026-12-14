# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo scan` of a directory when git is not on PATH (#1953): a plain directory is walked, a working tree is refused."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def _run(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess:
    """`repo <argv>` in a child whose PATH is an empty directory (so there is no git)."""
    empty = tmp_path / "empty-path"
    empty.mkdir(exist_ok=True)
    return subprocess.run([sys.executable, "cli.py", "repo", *argv], capture_output=True, text=True, cwd=PACKAGE_DIR,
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


def test_budget_of_a_working_tree_is_refused(tmp_path):
    root = _tree(tmp_path / "repo")
    (root / ".git").mkdir()
    _refused(_run(tmp_path, "budget", str(root)), root)
