# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a failed `eval check` leaves of its output directory (#2056)."""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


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
        if state.created_out:
            with contextlib.suppress(OSError):  # not empty: another run wrote into it meanwhile, and that stays
                out.rmdir()
        raise
