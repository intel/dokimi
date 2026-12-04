# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validate task JSON paths before and after exporting a repository evaluation tree."""

from __future__ import annotations

from pathlib import Path

from dokimi.files import InputError
from dokimi.repos.source import SourceArgumentError


def check_task_json_links(tree, manifest) -> None:
    """Refuse task links that leave the source repository before export (contract §3)."""
    _eval_dir, tasks = manifest.run_paths()
    # files() skips symlinked task-directory descendants; resolve task.json through each alias.
    task_prefix = f"{tasks}/"
    task_ids = {
        rel[len(task_prefix):].partition("/")[0]
        for rel in tree.files()
        if rel.startswith(task_prefix) and rel[len(task_prefix):]
    }
    for task_id in sorted(task_ids):
        rel = f"{tasks}/{task_id}/task.json"
        try:
            tree.resolve(rel)
        except SourceArgumentError as exc:
            if str(exc).startswith("path escapes the repository:"):
                raise InputError(str(exc)) from exc


def check_exported_task_json_links(content: Path, manifest) -> None:
    """Reject exported links outside eval_dir without pre-empting selection-aware loading."""
    eval_dir, tasks = manifest.run_paths()
    tasks_dir = content / Path(tasks).relative_to(eval_dir)
    root = content.resolve()
    if not tasks_dir.is_dir():
        return
    for task_dir in tasks_dir.iterdir():
        task_json = task_dir / "task.json"
        if not task_json.is_symlink() and not task_json.exists():
            continue
        try:
            # strict=False still resolves dangling symlinks, so an external missing target
            # is rejected. In-tree dangling links and loops are left to load_tasks(),
            # which knows whether the task was selected.
            target = task_json.resolve(strict=False)
            target.relative_to(root)
        except ValueError as exc:
            raise InputError(f"path escapes the repository: {tasks}/{task_dir.name}/task.json") from exc
        except (OSError, RuntimeError):
            # Do not let an unrelated broken link block a selected task; the loader
            # reports unresolved paths only when that task is actually selected.
            continue
