# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The task directories of a batch's exported eval dir (``<batch>/_eval/content``), found by name as ``repo run`` loads them."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from dokimi.digest_entries import listed_entries


def content_dir(batch: Path) -> Path:
    return batch / "_eval" / "content"


def task_dirs(content: Path) -> dict[str, list[Path]]:
    """Each directory under ``content`` that holds a ``task.json``, by its name (two may share one); empty without a
    ``content`` directory. A directory that cannot be listed raises its OSError: its tasks are not missing."""
    found: dict[str, list[Path]] = defaultdict(list)
    for path in sorted(p for p in (listed_entries(content) if content.is_dir() else []) if p.match("task.json")):
        found[path.parent.name].append(path.parent)
    return dict(found)
