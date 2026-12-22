# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run a call on a thread with a 256 KiB stack on Python 3.14+, so a parse nested too deep fails on every runner.

Before 3.14 the recursion limit stops `json.loads` long before 100,000 levels, so the call runs as is: 3.13 needs
more than 1 MiB of stack to reach its limit. CPython 3.14 stops it only when the C stack runs out, so the same
document parses on a runner with a large or unlimited stack (#820, #1265).

The stack is this small because glibc gives a new thread a cached stack of an exited thread when that stack is at
most 4 times the size asked for: asked for 4 MiB, the tests on `ubuntu-latest` (Python 3.14.11) still parsed the
document, on a larger stack an earlier test's thread left behind. Asked for 256 KiB, the thread gets at most 1 MiB:
under 11 bytes a level, less than one C call takes.
"""

from __future__ import annotations

import sys
import threading
from typing import Callable, TypeVar

T = TypeVar("T")

STACK_BYTES = 256 << 10
# a module constant, not an inline check: mypy reads the code as 3.11 and would call the 3.14 branch unreachable
STACK_BOUND = sys.version_info >= (3, 14)


def on_a_small_stack(call: Callable[[], T]) -> T:
    """Return what ``call()`` returns, or raise what it raises, having run it on a ``STACK_BYTES`` thread on 3.14+."""
    if not STACK_BOUND:
        return call()
    value: list[T] = []
    error: list[BaseException] = []

    def target() -> None:
        try:
            value.append(call())
        except BaseException as exc:  # noqa: BLE001 - re-raised on the calling thread below
            error.append(exc)

    previous = threading.stack_size(STACK_BYTES)
    try:
        thread = threading.Thread(target=target)
        thread.start()
    finally:
        threading.stack_size(previous)
    thread.join()
    if error:
        raise error[0]
    return value[0]
