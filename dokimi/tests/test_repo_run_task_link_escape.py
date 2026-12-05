# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#1277: repo run must not read task.json through a symlink outside the repository."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from repo_eval_fixture import make_repo
from dokimi.repos import RepoSource, load_manifest, open_source
from dokimi.repos.errors import PrepError, TaskPathEscapeError
from dokimi.repos.workspace import export_eval_dir, load_tasks

ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=n", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _exported_eval(root: Path, tmp_path: Path):
    tree = open_source(RepoSource.parse(str(root)))
    manifest = load_manifest(tree, ".agent-eval/repo-eval.yaml")
    content = export_eval_dir(tree, manifest, tmp_path / "content")
    return content, manifest


def test_unselected_dangling_task_link_does_not_block_selected_task(tmp_path: Path) -> None:
    """A broken link in an unselected task is not read while loading a selected task."""
    root, _ = make_repo(tmp_path / "fixture")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to("missing.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add unrelated dangling task link")

    content, manifest = _exported_eval(root, tmp_path)
    tasks = load_tasks(content, manifest, ["fix_add"], check_keys=False)

    assert [task.id for task in tasks] == ["fix_add"]


def test_unselected_external_task_link_is_still_refused(tmp_path: Path) -> None:
    """Selection does not permit an unselected task to smuggle an outside file into artifacts."""
    root, _ = make_repo(tmp_path / "fixture")
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to(outside)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add unrelated external task link")

    content, manifest = _exported_eval(root, tmp_path)
    with pytest.raises(TaskPathEscapeError, match="path escapes the repository"):
        load_tasks(content, manifest, ["fix_add"], check_keys=False)
    assert (content / "tasks/broken/task.json").is_symlink()
    assert outside.read_text(encoding="utf-8") == "{}"


def test_unselected_dangling_external_task_link_is_still_refused(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path / "fixture")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to(tmp_path / "missing.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add unrelated dangling external task link")

    content, manifest = _exported_eval(root, tmp_path)
    with pytest.raises(TaskPathEscapeError, match="path escapes the repository"):
        load_tasks(content, manifest, ["fix_add"], check_keys=False)
    exported_link = content / "tasks/broken/task.json"
    assert exported_link.is_symlink()
    assert exported_link.readlink() == tmp_path / "missing.json"


def test_task_file_link_within_eval_tree_keeps_task_directory(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path / "fixture")
    task = root / ".agent-eval/tasks/fix_add/task.json"
    alias = root / ".agent-eval/tasks/alias"
    alias.mkdir()
    (alias / "task.json").write_bytes(task.read_bytes())
    task.unlink()
    task.symlink_to("../alias/task.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "link task file within eval tree")

    content, manifest = _exported_eval(root, tmp_path)
    tasks = load_tasks(content, manifest, ["fix_add"], check_keys=False)

    assert tasks[0].dir == content / "tasks/fix_add"
    assert tasks[0].raw["id"] == "fix_add"


def test_unselected_task_symlink_loop_does_not_block_selected_task(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path / "fixture")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to("task.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add unrelated task symlink loop")

    content, manifest = _exported_eval(root, tmp_path)
    tasks = load_tasks(content, manifest, ["fix_add"], check_keys=False)

    assert [task.id for task in tasks] == ["fix_add"]


def test_selected_task_symlink_loop_is_reported(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path / "fixture")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to("task.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add selected task symlink loop")

    content, manifest = _exported_eval(root, tmp_path)
    with pytest.raises(PrepError, match="cannot resolve task.json"):
        load_tasks(content, manifest, ["broken"], check_keys=False)


def test_selected_task_strict_resolution_is_rechecked_for_escape(tmp_path: Path, monkeypatch) -> None:
    from dokimi.repos.task_files import resolve_task_paths

    content = tmp_path / "content"
    task = content / "tasks/broken/task.json"
    outside = tmp_path / "outside.json"
    original_resolve = Path.resolve

    def changing_resolve(path: Path, *, strict: bool = False) -> Path:
        if path == task:
            return task if strict is False else outside
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", changing_resolve)
    with pytest.raises(TaskPathEscapeError, match="path escapes the repository"):
        resolve_task_paths(
            {"broken": task},
            {"broken"},
            content,
            "tasks",
        )


def test_repo_run_helpers_surface_task_path_escapes(tmp_path: Path, monkeypatch) -> None:
    from dokimi.commands.repo_run import InputError, _require_grade, _uses_builtin_graders

    root, _ = make_repo(tmp_path / "fixture")
    content, manifest = _exported_eval(root, tmp_path)

    def reject_task_paths(*args, **kwargs):
        raise TaskPathEscapeError("task path escapes the exported tree")

    monkeypatch.setattr("dokimi.repos.workspace.load_tasks", reject_task_paths)
    with pytest.raises(InputError, match="task path escapes"):
        _require_grade(content, manifest, ["fix_add"])
    with pytest.raises(TaskPathEscapeError, match="task path escapes"):
        _uses_builtin_graders(content, manifest)


def test_selected_dangling_task_link_is_still_refused(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path / "fixture")
    broken = root / ".agent-eval/tasks/broken"
    broken.mkdir()
    (broken / "task.json").symlink_to("missing.json")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "add selected dangling task link")

    content, manifest = _exported_eval(root, tmp_path)
    with pytest.raises(PrepError, match="cannot resolve task.json"):
        load_tasks(content, manifest, ["broken"], check_keys=False)


def test_external_task_file_symlink_is_not_unlinked_through_directory_symlink(tmp_path: Path) -> None:
    """Reject a linked task directory without mutating a symlink in the host tree."""
    root, _ = make_repo(tmp_path / "fixture")
    outside_dir = tmp_path / "outside-task"
    outside_dir.mkdir()
    payload = tmp_path / "outside-payload.json"
    payload.write_text("{}", encoding="utf-8")
    external_task = outside_dir / "task.json"
    external_task.symlink_to(payload)

    task_dir = root / ".agent-eval/tasks/fix_add"
    shutil.rmtree(task_dir)
    task_dir.symlink_to(outside_dir, target_is_directory=True)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "link task directory containing external task symlink")

    content, manifest = _exported_eval(root, tmp_path)
    with pytest.raises(TaskPathEscapeError, match="path escapes the repository"):
        load_tasks(content, manifest, ["fix_add"], check_keys=False)

    assert task_dir.is_symlink()
    assert external_task.is_symlink()
    assert external_task.resolve() == payload.resolve()
    assert payload.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("suffix", ["", "@HEAD"], ids=["working-tree", "committed-tree"])
@pytest.mark.parametrize("link_kind", ["file", "directory"], ids=["task-file-link", "task-directory-link"])
def test_run_refuses_task_json_symlink_outside_repository(
    tmp_path: Path, suffix: str, link_kind: str,
) -> None:
    """A task file outside the repository must not be copied into the batch artifacts."""
    root, base = make_repo(tmp_path / "fixture")
    task = root / ".agent-eval/tasks/fix_add/task.json"
    payload = json.dumps({
        "id": "fix_add", "base": base, "prompt": "x", "grader": "calc", "gate": ["tests_pass"],
    })
    if link_kind == "file":
        outside = tmp_path / "outside.json"
        outside.write_text(payload, encoding="utf-8")
        task.unlink()
        task.symlink_to(outside)
    else:
        outside_dir = tmp_path / "outside-task"
        outside_dir.mkdir()
        (outside_dir / "task.json").write_text(payload, encoding="utf-8")
        shutil.rmtree(task.parent)
        task.parent.symlink_to(outside_dir, target_is_directory=True)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "link task.json outside the repository")

    docker = tmp_path / "fake-docker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    out_dir = tmp_path / "run"
    batch = out_dir / "escape"
    run = subprocess.run(
        [
            sys.executable, str(ROOT / "cli.py"), "repo", "run", str(root) + suffix,
            "--manifest", ".agent-eval/repo-eval.yaml", "--arm", "guidance:none", "--model", "m",
            "--name", "escape", "--out-dir", str(out_dir), "--task", "fix_add", "--image", "nonexist",
            "--bin", "/bin/true", "--docker", str(docker), "--agent-network", "bridge",
        ],
        capture_output=True, text=True, cwd=ROOT,
    )
    output = run.stdout + run.stderr
    assert "Traceback" not in output, output
    assert "path escapes the repository" in output, output
    assert run.returncode == 2, output
    assert not (batch / "_eval/content/tasks/fix_add/task.json").exists()
