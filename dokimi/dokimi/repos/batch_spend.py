# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A `repo run` batch's spend: reserve each cell's cap against --max-batch-usd and keep the total in ``_eval/spend.json`` so a resumed batch counts what earlier invocations spent. Kept out of runner.py,
which is at its size cap."""

from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path
from typing import Any

from . import batch_ledger


SPEND_FILE = "spend.json"


def _reserve(state: dict[str, Any], lock: threading.Lock, max_batch_usd: float | None, cell_dir: Path,
             ceiling: float, force: bool) -> float | None:
    """Reserve a cell's harness budget against the batch cap, and return what it reserved. A finished cell that
    is kept reserves nothing; None (counted as budget_stopped) once the cap is spent for a cell that may run,
    which includes a finished cell that --force reruns."""
    done = batch_ledger.is_done(cell_dir)
    with lock:
        if max_batch_usd is not None and state["spent"] + state["reserved"] >= max_batch_usd and (force or not done):
            state["budget_stopped"] += 1
            return None
        reserved = ceiling if force or not done else 0.0
        state["reserved"] += reserved
        return reserved


def _read_batch_spend(batch_dir: Path, capped: bool = True) -> float:
    """What the batch's earlier invocations charged (``_eval/spend.json``); a file that cannot be read stops the
    run, since the cap cannot be enforced without it. Without a cap (``capped`` False) nothing is enforced, so
    a file that is unusable counts as 0 and the run's first charge replaces it."""
    path = batch_dir / "_eval" / SPEND_FILE
    if not os.path.lexists(path):
        return 0.0
    try:
        total = json.loads(path.read_text(encoding="utf-8"))["spent_usd"]
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            raise ValueError(f"spent_usd is {total!r}, not a number")
        spent = float(total)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        if not capped:
            return 0.0
        raise ValueError(f"cannot read the batch spend {path}: {exc}; remove it to start the cap again") from exc
    if not math.isfinite(spent) or spent < 0:  # NaN would never trip the cap
        if not capped:
            return 0.0
        raise ValueError(f"the batch spend {path} is {spent}, not a usable total; remove it to start the cap again")
    return spent


def _write_batch_spend(batch_dir: Path, spent: float) -> None:
    batch_ledger.write_json(batch_dir / "_eval" / SPEND_FILE, {"spent_usd": spent})
