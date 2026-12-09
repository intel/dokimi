# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""How much a call's CPU time grows from size n to 16n: the bound of the linear-scan tests (#505).

A ratio at or above the caller's limit (:data:`GROWTH_LIMIT` by default) is measured again, up to :data:`ATTEMPTS` times, keeping the best sample of each size over the attempts (#1007).
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from typing import Any

FACTOR = 16  # the larger size over the smaller: a 4x margin each side of GROWTH_LIMIT
GROWTH_LIMIT = 64  # CPU time at 16n over that at n: about 16 for linear work, 256 for quadratic
ATTEMPTS = 3  # a ratio at or above the caller's limit (GROWTH_LIMIT by default) is measured again, this many times in all (#1007)
STEPS = 20  # a sample spans at least this many clock steps, so one step is at most 5% of it


def clock_step(clock: Callable[[], float] = time.process_time) -> float:
    """The smallest advance ``clock`` shows: about a microsecond on Linux, about 16 ms on Windows."""
    start = clock()
    while (now := clock()) == start:
        pass
    return now - start


def _sample(clock: Callable[[], float], call: Callable[[], Any], loops: int) -> tuple[float, Any]:
    """CPU time of ``loops`` runs of ``call``, GC off, and the last run's result; GC is left as it was."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        start, result = clock(), None
        for _ in range(loops):
            result = call()
        return clock() - start, result
    finally:
        if enabled:
            gc.enable()


def growth(timed: Callable[[int], Callable[[], Any]], n: int, reps: int = 5,
           clock: Callable[[], float] = time.process_time, limit: float = GROWTH_LIMIT) -> tuple[float, Any]:
    """CPU time of the call ``timed(FACTOR * n)`` returns over that of ``timed(n)``'s, and the call's result.

    A sample runs a call ``loops`` times, ``loops`` doubled until the call at n spans :data:`STEPS`
    steps of ``clock``: a coarse clock (Windows) times a short call as 0. Both sizes run as many
    loops; the best of ``reps`` interleaved samples each: a slow or busy runner slows both sizes,
    not the ratio (#505). A burst of load on the 16n samples can still lift the ratio to
    ``limit``, the bound the caller asserts (:data:`GROWTH_LIMIT` by default), or more: then the
    measurement runs again, up to :data:`ATTEMPTS` in all, and the best sample of each size over
    all attempts so far gives the ratio (#1007). A burst never lowers a best sample, so one on the
    n samples of a later attempt cannot hide quadratic work; it stays near 256. Linear work that
    passes the first time is measured once. The result is the last call's.
    """
    calls = [timed(n), timed(FACTOR * n)]
    floor, loops = STEPS * clock_step(clock), 1
    while _sample(clock, calls[0], loops)[0] < floor:
        loops *= 2
    best, result = [float("inf")] * 2, None
    for _ in range(ATTEMPTS):
        for _ in range(reps):
            for k, call in enumerate(calls):
                elapsed, result = _sample(clock, call, loops)
                best[k] = min(best[k], elapsed)
        if best[1] / best[0] < limit:
            break
    return best[1] / best[0], result
