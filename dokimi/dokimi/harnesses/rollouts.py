# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The rollout files of a BenchFlow or Harbor jobs dir (``<jobs>/<job>/<trial>/...``).

A missing jobs dir has no rollout. A jobs dir or a job dir that cannot be listed raises its OSError, which names it,
where a glob gave nothing and the cell read as one that wrote no result (#1509).
"""

from __future__ import annotations

import os
from pathlib import Path

from dokimi.digest_entries import children_matching


def result_files(directory: Path) -> list[Path]:
    """``directory/<child>/result.json`` for each child that holds an entry of that name, as ``directory.glob("*/result.json")``
    finds them, except that a directory that cannot be listed or a child that cannot be searched raises its OSError."""
    found = []
    for child in children_matching(directory, "*"):
        try:
            (child / "result.json").lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        found.append(child / "result.json")
    return found


def rollout_dirs(jobs_dir: Path) -> list[Path]:
    """Every rollout dir (``<job>/<task>__<id>``) under a jobs dir, whether or not it got as far as a ``result.json``
    (a kill or a hard deadline leaves none)."""
    return sorted(p for job in children_matching(jobs_dir, "*") for p in children_matching(job, "*__*") if p.is_dir())


def rollout_results(jobs_dir: Path) -> list[Path]:
    """Every rollout ``result.json`` under a BenchFlow jobs dir, oldest first.

    A link is ordered by its own time, so a dangling one stays in the list for the reader that opens it to name.
    """
    found = [path for job in children_matching(jobs_dir, "*") for path in result_files(job)]
    return sorted(found, key=lambda p: p.lstat().st_mtime)


def harbor_results(jobs_dir: Path) -> tuple[list[Path], bool]:
    """``(<job>/<trial>/result.json files, whether a <job>/result.json exists)`` under a Harbor jobs dir."""
    jobs = children_matching(jobs_dir, "*")
    return sorted(path for job in jobs for path in result_files(job)), bool(result_files(jobs_dir))


def look_for_rollouts(jobs_dir: Path) -> tuple[list[Path], int, str | None]:
    """``(result.json files, rollout dir count, error)``: a jobs or job dir that cannot be listed is the cell's error
    naming it, not a cell with no result.json."""
    try:
        return rollout_results(jobs_dir), len(rollout_dirs(jobs_dir)), None
    except OSError as exc:
        return [], 0, f"benchflow: {cannot_list(exc, jobs_dir)}"


def unreadable_or(path: Path, otherwise: str) -> str:
    """``benchflow: cannot read <file>: <reason>`` when ``path`` cannot be opened (a dangling or looping link, no
    permission), else ``otherwise``. The file is opened, not read, and without waiting for a writer on a pipe."""
    try:
        os.close(os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)))
    except OSError as exc:
        return f"benchflow: cannot read {exc.filename or path}: {exc.strerror or exc}"
    return otherwise


def cannot_list(exc: OSError, fallback: Path | None) -> str:
    """``cannot list <dir>: <reason>`` for the OSError of a listing: the directory it names, else ``fallback``."""
    return f"cannot list {exc.filename or fallback}: {exc.strerror or exc}"
