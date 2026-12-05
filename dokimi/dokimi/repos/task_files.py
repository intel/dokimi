# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Resolve and read task files from the exported eval tree."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import PrepError, TaskPathEscapeError


def resolve_task_paths(
    paths: dict[str, Path], wanted: set[str], content_root: Path, task_root: str,
) -> dict[str, tuple[Path, Path]]:
    """Validate containment for every discovered task before resolving selected files.

    This function deliberately does not unlink or otherwise clean up rejected paths:
    an exported entry can resolve through a directory symlink into caller-owned files.
    """
    found: dict[str, tuple[Path, Path]] = {}
    for task_id, path in paths.items():
        shown = f"{task_root}/{task_id}/task.json"
        try:
            resolved = path.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            if task_id not in wanted:
                continue
            raise PrepError(f"{shown}: cannot resolve task.json: {exc}") from exc
        if not resolved.is_relative_to(content_root):
            raise TaskPathEscapeError(
                f"{shown}: path escapes the repository (resolves outside the exported eval tree)"
            )
        if task_id not in wanted:
            continue
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise PrepError(f"{shown}: cannot resolve task.json: {exc}") from exc
        if not resolved.is_relative_to(content_root):
            raise TaskPathEscapeError(
                f"{shown}: path escapes the repository (resolves outside the exported eval tree)"
            )
        found[task_id] = (path, resolved)
    return found


def read_task_json(path: Path, shown: str) -> Any:
    """Parse task JSON and report malformed content with its repository path."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        raise PrepError(f"{shown}: cannot read task.json: {type(exc).__name__}: {str(exc)[:200]}") from exc
