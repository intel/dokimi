# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval check` guidance links that are no file and patches under submodules (#1304)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dokimi.repos import GitTree, WorkTree, check_repo, load_manifest
from tests.test_repo_manifest import SHA, _git_commit, _repo, _task, _write


def _guidance_links(tmp_path: Path, loop: bool) -> Path:
    root = tmp_path / "links"
    (root / "real").mkdir(parents=True)
    _write(root, "real/a.md", "hi\n")
    _write(root, "docs/ok.md", "ok\n")
    if loop:
        (root / "docs/a.md").symlink_to("b.md")
        (root / "docs/b.md").symlink_to("a.md")
    else:
        (root / "docs/x.md").symlink_to("../real")
    _write(root, ".agent-eval/repo-eval.yaml",
           'schema: repo_manifest.v1\nid: toy\nsource: {url: "https://example.invalid/toy"}\n'
           'guidance: {globs: ["docs/*.md"]}\n')
    return root


@pytest.mark.parametrize("loop", [False, True])
@pytest.mark.parametrize("rev", [False, True])
def test_guidance_match_that_is_no_file_is_warned(tmp_path, loop, rev):
    """#1304: `eval check` warns about a guidance link to a directory or a loop, as `repo scan` does."""
    root = _guidance_links(tmp_path, loop)
    tree = WorkTree(root)
    if rev:
        sha = _git_commit(root)
        tree = GitTree(root / ".git", sha)
    report = check_repo(tree, load_manifest(tree, ".agent-eval/repo-eval.yaml"))
    bad = ["docs/a.md", "docs/b.md"] if loop else ["docs/x.md"]
    assert "docs/ok.md" in report.guidance_files
    assert not any("docs/ok.md" in w for w in report.warnings)
    for path in bad:
        assert any(w.startswith(f"guidance file not scanned: {path}: ") for w in report.warnings), report.warnings


def test_patch_under_a_gitlink_names_the_submodule(tmp_path):
    """#1304: a patch below a submodule is missing from the commit; the error says why."""
    root = _repo(tmp_path)
    _task(root, "fix_one", setup_patch="sub/bug.patch", gate=["strict_pass"])
    root_git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root)]
    subprocess.run([*root_git, "init", "-q"], check=True)
    subprocess.run([*root_git, "add", "-A"], check=True)
    subprocess.run([*root_git, "update-index", "--add", "--cacheinfo",
                    "160000," + "1" * 40 + ",dev/evals/tasks/fix_one/sub"], check=True)
    subprocess.run([*root_git, "commit", "-q", "-m", "i"], check=True)
    sha = subprocess.run([*root_git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree = GitTree(root / ".git", sha)
    report = check_repo(tree, load_manifest(tree, "dev/evals/repo-eval.yaml"))
    text = "\n".join(report.errors)
    assert "patch file does not exist: sub/bug.patch" in text
    assert "dev/evals/tasks/fix_one/sub is a submodule" in text
    # a plain missing patch keeps the short message
    _task(root, "fix_one", setup_patch="nope.patch", gate=["strict_pass"])
    subprocess.run([*root_git, "commit", "-qam", "j"], check=True)
    sha = subprocess.run([*root_git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree = GitTree(root / ".git", sha)
    report = check_repo(tree, load_manifest(tree, "dev/evals/repo-eval.yaml"))
    assert any(e.endswith("patch file does not exist: nope.patch") for e in report.errors), report.errors


def _git_run(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize("loop", [False, True])
def test_guidance_link_at_a_task_base_is_warned(tmp_path, loop):
    """#1304: the guidance count at a task base warns about a match that is no file, as the eval tree does."""
    root = _repo(tmp_path)
    _git_run(root, "init", "-q")
    (root / "AGENTS.md").unlink()
    if loop:
        (root / "AGENTS.md").symlink_to("loop.md")
        (root / "loop.md").symlink_to("AGENTS.md")
    else:
        (root / "AGENTS.md").symlink_to("src")
    _git_run(root, "add", "-A")
    _git_run(root, "commit", "-q", "-m", "base")
    base = _git_run(root, "rev-parse", "HEAD")
    (root / "AGENTS.md").unlink()
    if loop:
        (root / "loop.md").unlink()
    _write(root, "AGENTS.md", "# guidance\n")
    for name in ("fix_one", "review_two"):
        task = root / f"dev/evals/tasks/{name}/task.json"
        task.write_text(task.read_text(encoding="utf-8").replace(SHA, base), encoding="utf-8")
    _git_run(root, "add", "-A")
    _git_run(root, "commit", "-q", "-m", "tasks")
    tree = GitTree(root / ".git", _git_run(root, "rev-parse", "HEAD"))
    report = check_repo(tree, load_manifest(tree, "dev/evals/repo-eval.yaml"), lambda rev: GitTree(root / ".git", rev))
    assert not any("guidance file not scanned: AGENTS.md" in w for w in report.warnings if "at base" not in w)
    at_base = [w for w in report.warnings if "guidance file not scanned at base" in w and "AGENTS.md" in w]
    assert len(at_base) == 1 and base in at_base[0], report.warnings  # two tasks share the base: one warning naming it
    assert "fix_one" not in at_base[0] and "review_two" not in at_base[0], at_base


@pytest.mark.parametrize("target", ["sub", "sub/patches"])
def test_patch_under_a_gitlink_reached_through_a_directory_link_names_the_submodule(tmp_path, target):
    """#1304: `alias` leads into the submodule, so the message names `sub`."""
    root = _repo(tmp_path)
    _task(root, "fix_one", setup_patch="alias/bug.patch", gate=["strict_pass"])
    (root / "dev/evals/tasks/fix_one/alias").symlink_to(target)
    _git_run(root, "init", "-q")
    _git_run(root, "add", "-A")
    _git_run(root, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",dev/evals/tasks/fix_one/sub")
    _git_run(root, "commit", "-q", "-m", "i")
    tree = GitTree(root / ".git", _git_run(root, "rev-parse", "HEAD"))
    report = check_repo(tree, load_manifest(tree, "dev/evals/repo-eval.yaml"))
    assert any("alias/bug.patch" in e and "dev/evals/tasks/fix_one/sub is a submodule" in e for e in report.errors), report.errors


def test_guidance_resolve_oserror_is_a_warning_not_a_crash(tmp_path, monkeypatch):
    """A stat that fails (a directory without search permission) is reported like any unreadable guidance file."""
    root = tmp_path / "perm"
    _write(root, "docs/ok.md", "ok\n")
    _write(root, ".agent-eval/repo-eval.yaml",
           'schema: repo_manifest.v1\nid: toy\nsource: {url: "https://example.invalid/toy"}\n'
           'guidance: {globs: ["docs/*.md"]}\n')

    def denied(self, path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(WorkTree, "resolve", denied)
    report = check_repo(WorkTree(root), load_manifest(WorkTree(root)))
    assert any(w.startswith("guidance file not scanned: docs/ok.md") and "Permission denied" in w
               for w in report.warnings), report.warnings
