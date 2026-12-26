# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The lock of a batch directory, ``<batch>/_eval/lock``."""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from dokimi.repos.container import ContainerError

# mutation-ok[bump-int]: a bound no real sequence of refused runs reaches, so 101 behaves as 100
_ATTEMPTS = 100  # each further one needs another run to remove the lock or its directory again


class BatchBusy(ContainerError):
    """Another ``repo run`` holds the batch directory."""


@contextlib.contextmanager
def batch_lock(batch_dir: Path) -> Iterator[None]:
    """Hold ``<batch>/_eval/lock`` for one invocation: a second one on a live batch would replace its
    cells' run directories while their agents run, and grade them."""
    path = batch_dir / "_eval" / "lock"
    busy = f"batch {batch_dir} is in use by another `repo run`; wait for it, or give `repo run` another --name"
    for attempt in range(_ATTEMPTS):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            f = open(path, "a+", encoding="utf-8", errors="replace")  # noqa: SIM115 - closed by the `with` below
        except (FileExistsError, FileNotFoundError):  # a refused run can remove `_eval` between these two calls
            if attempt == _ATTEMPTS - 1:
                raise
            continue
        with f:
            try:
                _lock_file(f)
            except OSError as exc:
                raise BatchBusy(busy) from exc
            if _still_at(f, path):
                yield
                return
    raise BatchBusy(busy)


def _still_at(f: Any, path: Path) -> bool:
    """Whether ``f`` is still the file at ``path``: a refused run unlinks its lock, and a lock on that file excludes
    no later run."""
    if sys.platform == "win32":  # an open file cannot be unlinked there
        return True
    try:
        return os.path.samestat(os.fstat(f.fileno()), os.stat(path))
    except FileNotFoundError:
        return False  # mutation-ok[return-none]: the one caller tests its truth


def _lock_file(f: Any) -> None:
    if sys.platform == "win32":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
