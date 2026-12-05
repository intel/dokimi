# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validate task paths before and after exporting a repository evaluation tree."""

from __future__ import annotations

from pathlib import Path

from dokimi.files import InputError
from dokimi.repos.source import SourceArgumentError


def _check_source_path(tree, path: str, *, dirs: bool = False) -> None:
    """Convert confirmed repository escapes; leave other resolution errors to the loader."""
    try:
        tree.resolve(path, dirs=dirs)
    except SourceArgumentError as exc:
        if str(exc).startswith("path escapes the repository:"):
            raise InputError(str(exc)) from exc


def check_task_json_links(tree, manifest) -> None:
    """Refuse task directories and task files that leave the source repository (contract §3)."""
    _eval_dir, tasks = manifest.run_paths()
    files = tree.files()
    # A symlinked tasks root is itself an entry, even when it has no children.
    if tasks in files:
        _check_source_path(tree, tasks, dirs=True)
    task_prefix = f"{tasks}/"
    task_ids = {
        rel[len(task_prefix):].partition("/")[0]
        for rel in files
        if rel.startswith(task_prefix) and rel[len(task_prefix):]
    }
    for task_id in sorted(task_ids):
        task_dir = f"{tasks}/{task_id}"
        _check_source_path(tree, task_dir, dirs=True)
        _check_source_path(tree, f"{task_dir}/task.json")


def _refuse_export_escape(path: Path, root: Path, kind: str, shown: str) -> bool:
    """Refuse a resolved path outside the exported eval tree; defer loops and other resolution errors."""
    try:
        path.resolve(strict=False).relative_to(root)
    except ValueError as exc:
        raise InputError(f"{kind} escapes the exported eval directory: {shown}") from exc
    except (OSError, RuntimeError):
        return False
    return True


def check_exported_task_json_links(content: Path, manifest) -> None:
    """Reject exported task paths outside eval_dir without pre-empting selection-aware loading."""
    eval_dir, tasks = manifest.run_paths()
    tasks_dir = content / Path(tasks).relative_to(eval_dir)
    root = content.resolve()
    if not _refuse_export_escape(tasks_dir, root, "tasks directory", tasks):
        return
    if not tasks_dir.is_dir():
        return
    for task_dir in tasks_dir.iterdir():
        shown_dir = f"{tasks}/{task_dir.name}"
        if not _refuse_export_escape(task_dir, root, "task directory", shown_dir):
            continue
        task_json = task_dir / "task.json"
        if not task_json.is_symlink() and not task_json.exists():
            continue  # mutation-ok[delete-statement]: absent in-tree task files are still contained
        _refuse_export_escape(task_json, root, "task link", f"{shown_dir}/task.json")
