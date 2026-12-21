# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a failed `eval check` leaves of its output directory (#2056)."""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextlib.contextmanager
def _removed_on_failure(out: Path) -> Iterator[dict[str, bool]]:
    """Leave ``out`` as it was when the body fails: remove ``out`` if this run created it, else only the ``_eval`` and
    ``check`` entries it created. A verdict (a task that is BROKEN) is no failure, and once the body sets
    ``started`` the tasks run and their logs stay, also when the run is interrupted."""
    state = {"started": False}
    try:
        created = not out.exists()
        before = set(os.listdir(out)) if not created else set()
    except OSError:  # cannot tell what was there: remove nothing, and the body reports the error
        created, before = False, {"_eval", "check"}
    try:
        yield state
    except BaseException:
        if state["started"]:
            raise
        if created:
            shutil.rmtree(out, ignore_errors=True)
        else:
            for name in ("_eval", "check"):
                if name not in before:
                    shutil.rmtree(out / name, ignore_errors=True)
        raise
