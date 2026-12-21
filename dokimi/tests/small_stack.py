# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run a call on a thread with a fixed 4 MiB stack, so a parse nested too deep fails on every Python and runner.

Before 3.14 the recursion limit stops `json.loads` long before 100,000 levels. CPython 3.14 stops it only when the
C stack runs out, so the same document parses on a runner with a large or unlimited stack (#820, #1265).
"""

from __future__ import annotations

import threading
from typing import Callable, TypeVar

T = TypeVar("T")

STACK_BYTES = 4 << 20


def on_a_small_stack(call: Callable[[], T]) -> T:
    """Return what ``call()`` returns, or raise what it raises, having run it on a ``STACK_BYTES`` thread."""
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
