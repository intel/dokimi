# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a failed `eval check` (#2056) or a refused `repo run` (#2196) leaves of its output directory."""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.repos.batch_spend import SPEND_FILE
from dokimi.repos.cell_replace import REPLACED, UNFINISHED, remove_tree
from dokimi.repos.events import convert
from dokimi.repos.sign_in import NotSignedIn

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager


class _Cleanup:
    """What the body of :func:`_removed_on_failure` owns. ``started`` is set once the tasks run."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.started = False
        self.created_out = False
        self.created_eval = False

    def acquire(self) -> None:
        """Create ``out`` and ``out/_eval`` with ``mkdir``, which fails if the path exists: a path this call made is this
        run's, and one that was there (a sibling check's, or an earlier run's) is not and is never removed."""
        self.out.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            self.out.mkdir()
            self.created_out = True
        with contextlib.suppress(FileExistsError):
            (self.out / "_eval").mkdir()
            self.created_eval = True

    def remove_created(self) -> None:
        """Remove ``out/_eval`` and ``out``, each only if ``acquire`` made it and it is empty by now."""
        for made, path in ((self.created_eval, self.out / "_eval"), (self.created_out, self.out)):
            if made:
                with contextlib.suppress(OSError):  # not empty: another run wrote into it meanwhile, and that stays
                    path.rmdir()


@contextlib.contextmanager
def _removed_on_failure(out: Path) -> Iterator[_Cleanup]:
    """Leave ``out`` as it was when the body fails: remove the ``_eval`` and the ``out`` that ``acquire`` created, and
    nothing it did not. ``out`` goes only while empty, so a report another check wrote there meanwhile stays. A verdict
    (a task that is BROKEN) is no failure, and once the body sets ``started`` the tasks run and their logs stay, also
    when the run is interrupted."""
    state = _Cleanup(out)
    try:
        yield state
    except BaseException:
        if state.started:
            raise
        if state.created_eval:
            shutil.rmtree(out / "_eval", ignore_errors=True)
        state.remove_created()
        raise


def hold_batch(stack: contextlib.ExitStack, lock: AbstractContextManager[None], batch_dir: Path, trace: str) -> None:
    """Take ``repo run``'s batch ``lock`` on ``stack``; while it is held, a failure before the first cell removes what
    this run added (:func:`_removed_before_a_cell`). ``trace`` is the harness profile's trace format."""
    owned = _Cleanup(batch_dir)
    had_lock = os.path.lexists(batch_dir / "_eval" / "lock")
    with contextlib.suppress(OSError):  # the lock reports a path that cannot be made, in its own words
        owned.acquire()
    stack.enter_context(lock)  # BatchBusy leaves here: a run that never held the lock removes nothing
    stack.enter_context(_removed_before_a_cell(owned, had_lock, trace))


@contextlib.contextmanager
def _removed_before_a_cell(owned: _Cleanup, had_lock: bool, trace: str) -> Iterator[None]:
    """On a failure with no cell started and no spend recorded, remove the ``_eval`` entries this run added, then the
    directories it made. Nothing outside ``_eval`` is removed: a cell there may be an earlier run's, put back."""
    batch_dir, work = owned.out, owned.out / "_eval"
    try:
        held = set(os.listdir(work))
        cells = _cell_dirs(batch_dir, work / REPLACED, work / UNFINISHED)
        spent = _spend_record(work)
    except OSError:  # what was there is unknown: remove nothing
        yield
        return
    try:
        yield
    except BaseException as exc:
        with contextlib.suppress(OSError):  # a failed removal must not replace the refusal
            started = _cell_dirs(batch_dir, work / UNFINISHED) - cells  # a --force rerun that wrote no result
            if not started and _spend_record(work) == spent:
                added = set(os.listdir(work)) - held - {"lock", REPLACED, UNFINISHED}
                if _may_have_paid(work / "sign-in" / "agent.stdout", trace, exc):
                    added.discard("sign-in")
                for name in added:
                    _remove(work / name)
                if not had_lock:
                    _remove(work / "lock")  # Windows keeps the open file, so its directories stay too
                owned.remove_created()
        raise


def _cell_dirs(*roots: Path) -> set[tuple[int, int]]:
    """The directories in ``roots`` but ``_eval``, by inode and mtime: a rename keeps both, a new cell has new ones."""
    found: set[tuple[int, int]] = set()
    for root in roots:
        with contextlib.suppress(FileNotFoundError):
            for name in os.listdir(root):
                if name != "_eval" and (root / name).is_dir():
                    stat = os.lstat(root / name)
                    found.add((stat.st_ino, stat.st_mtime_ns))
    return found


def _spend_record(work: Path) -> bytes | None:
    path = work / SPEND_FILE
    return path.read_bytes() if path.is_file() else None


def _may_have_paid(stdout: Path, trace: str, exc: BaseException) -> bool:
    """Whether the sign-in call's trace may be the only record of money spent: it reports a cost, or it reports none
    and the run did not end on the harness's own "not signed in"."""
    if not stdout.is_file():
        return False
    text = stdout.read_text(encoding="utf-8", errors="replace")
    cost = convert(trace, text).cost_usd
    if cost is not None:
        return cost > 0
    return bool(text) and not isinstance(exc.__cause__, NotSignedIn)


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        if path.is_dir() and not path.is_symlink():
            remove_tree(path)
        else:
            path.unlink()
