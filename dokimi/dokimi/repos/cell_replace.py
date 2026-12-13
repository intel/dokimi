# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""How ``repo run --force`` replaces a finished cell: the old directory waits in ``<batch>/_eval/replaced/`` until
the rerun writes its own ``result.json``, so a rerun that writes none (a crash, an error, Ctrl-C) costs no result the
next run can reuse (#687).

A run killed while a cell is aside leaves it there; the next run of the batch settles it before it reads any cell
(:func:`settle_replaced`), under the batch lock, as :func:`kept_until_replaced` does when a rerun ends.
"""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

from dokimi.digest_entries import children_matching, unlistable_message
from .batch_ledger import UnreadableResult, finished_result, is_done, recorded_execution
from .errors import PrepError

REPLACED = "replaced"  # in the batch's ``_eval``
UNFINISHED = "unfinished"  # in the batch's ``_eval``: the files of the last rerun that wrote no result


@contextlib.contextmanager
def kept_until_replaced(rd: Path, force: bool, execution_of: Callable[[str], str | None],
                        log: Callable[[str], None]) -> Iterator[None]:
    """With ``force``, move the finished cell ``rd`` aside while its rerun runs, and settle it afterwards
    (:func:`_settle`). Without ``force``, or for an unfinished cell, nothing moves."""
    if not (force and is_done(rd)):
        yield
        return
    aside = rd.parent / "_eval" / REPLACED / rd.name
    aside.parent.mkdir(parents=True, exist_ok=True)
    rd.rename(aside)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):  # the rerun's own outcome is what the cell reports; the next run settles
            _settle(rd, aside, execution_of, log)


def settle_replaced(batch_dir: Path, execution_of: Callable[[str], str | None], log: Callable[[str], None]) -> None:
    """Settle every cell a killed ``--force`` run left aside, as :func:`_settle` does when a rerun ends.
    Only directories are cells; one that cannot be listed is a :class:`PrepError`, as an unlistable batch is."""
    root = batch_dir / "_eval" / REPLACED
    try:
        found = children_matching(root, "*")
    except OSError as exc:
        raise PrepError(f"{unlistable_message(root, exc)}; the cells a --force run put aside there cannot be "
                        "put back") from exc
    for aside in found:
        if aside.is_dir() and not aside.is_symlink():
            _settle(batch_dir / aside.name, aside, execution_of, log)


def _settle(rd: Path, aside: Path, execution_of: Callable[[str], str | None], log: Callable[[str], None]) -> None:
    """The rerun wrote ``result.json``: the old cell goes. It did not: the old cell comes back when this run would
    reuse it (``execution_of``: the execution id this run gives the cell, None outside its plan), the rerun's files
    going to ``_eval/unfinished/``; else the old one stays aside and the rerun's cell is left to run again."""
    if is_done(rd):
        remove_tree(aside)
        return
    wanted = execution_of(rd.name)
    if wanted is None:  # nothing to compare it with
        log(f"{rd.name}: not in this run's plan; its earlier result stays in {aside} until a run of the cell settles it")
        return
    if _kept_execution(aside) != wanted:
        log(f"{rd.name}: its earlier result, of another execution than this run's, stays in {aside}; the cell has "
            "no result until it runs again")
        return
    kept = ""
    if rd.exists():
        unfinished = rd.parent / "_eval" / UNFINISHED / rd.name
        if unfinished.exists():
            remove_tree(unfinished)
        unfinished.parent.mkdir(parents=True, exist_ok=True)
        rd.rename(unfinished)
        kept = f"; the rerun's files are in {unfinished}"
    aside.rename(rd)
    log(f"{rd.name}: the rerun wrote no result.json, so the cell keeps its earlier result{kept}")


def _kept_execution(aside: Path) -> str | None:
    try:
        return recorded_execution(finished_result(aside / "result.json")).get("id")
    except (OSError, UnreadableResult):  # nothing says how it ran: this run could not reuse it
        return None


def remove_tree(path: Path) -> None:
    """``shutil.rmtree`` after making every directory writable again: an agent may leave ``chmod 555``."""
    pending = [path]
    while pending:
        here = pending.pop()
        with contextlib.suppress(OSError):
            here.chmod(0o700)  # mutation-ok[bump-int]: 0o701 leaves the owner rwx too
            pending.extend(p for p in here.iterdir() if p.is_dir() and not p.is_symlink())
    shutil.rmtree(path)
