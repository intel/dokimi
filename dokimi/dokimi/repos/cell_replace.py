# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""How ``repo run --force`` replaces a finished cell: the old directory waits in ``<batch>/_eval/replaced/`` until
the rerun writes its own ``result.json``, so a rerun that writes none (a crash, an error, Ctrl-C) costs no result (#687).

A run killed while a cell is aside leaves it there; the next run of the batch settles it before it reads any cell
(:func:`settle_replaced`), under the batch lock, as :func:`kept_until_replaced` does when a rerun ends.
"""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Iterator
from pathlib import Path

from dokimi.digest_entries import children_matching, unlistable_message
from .batch_ledger import is_done
from .errors import PrepError

REPLACED = "replaced"  # in the batch's ``_eval``


@contextlib.contextmanager
def kept_until_replaced(rd: Path, force: bool) -> Iterator[None]:
    """With ``force``, move the finished cell ``rd`` aside while its rerun runs; afterwards drop it when the rerun
    wrote ``result.json``, else put it back. Without ``force``, or for an unfinished cell, nothing moves."""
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
            _settle(rd, aside)


def settle_replaced(batch_dir: Path) -> None:
    """Settle every cell a killed ``--force`` run left aside: its rerun's result if it wrote one, else the old cell.
    Only directories are cells; one that cannot be listed is a :class:`PrepError`, as an unlistable batch is."""
    root = batch_dir / "_eval" / REPLACED
    try:
        found = children_matching(root, "*")
    except OSError as exc:
        raise PrepError(f"{unlistable_message(root, exc)}; the cells a --force run put aside there cannot be "
                        "put back") from exc
    for aside in found:
        if aside.is_dir() and not aside.is_symlink():
            _settle(batch_dir / aside.name, aside)


def _settle(rd: Path, aside: Path) -> None:
    if is_done(rd):
        remove_tree(aside)
        return
    if rd.exists():
        remove_tree(rd)
    aside.rename(rd)


def remove_tree(path: Path) -> None:
    """``shutil.rmtree`` after making every directory writable again: an agent may leave ``chmod 555``."""
    pending = [path]
    while pending:
        here = pending.pop()
        with contextlib.suppress(OSError):
            here.chmod(0o700)
            pending.extend(p for p in here.iterdir() if p.is_dir() and not p.is_symlink())
    shutil.rmtree(path)
