# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Wait for a thread, process or timer on the condition it reaches, not on a fixed sleep.

``scripts/check_test_timing.py`` fails a new ``time.sleep`` or ``threading.Timer`` call in ``tests/``;
this is the one file it does not look at. A failed wait calls ``pytest.fail`` with the condition named.
A test whose child must reach a point before ``process.run``'s timeout fires gates the timeout on that
point instead (``fire_timeout_once``, ``hold_the_clock_until``).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import pytest

from dokimi import process

T = TypeVar("T")


def poll_until(predicate: Callable[[], object], timeout: float, interval: float = 0.02) -> bool:
    """Call ``predicate`` every ``interval`` seconds until it returns a truthy value (True), or until
    ``timeout`` seconds have passed, after one last call (False). It never raises for a timeout. The first
    call counts whatever it takes; a later call that returns a truthy value after the deadline (a long
    sleep, or a slow predicate) does not count: False."""
    deadline = time.monotonic() + timeout
    first = True
    while True:
        if predicate():
            return first or time.monotonic() <= deadline
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))
        first = False


def wait_until(predicate: Callable[[], T], timeout: float, *, what: str, interval: float = 0.02) -> T:
    """The first truthy value ``predicate`` returns within ``timeout`` seconds. Otherwise the test fails
    (``pytest.fail``) with ``gave up after <timeout> s waiting for <what>``."""
    found: list[T] = []

    def check() -> bool:
        value = predicate()
        if value:
            found.append(value)
        return bool(value)

    if not poll_until(check, timeout, interval):
        pytest.fail(f"gave up after {timeout} s waiting for {what}")
    return found[-1]


def wait_for_event(event: threading.Event, timeout: float, *, what: str) -> None:
    """Return once ``event`` is set; fail the test as ``wait_until`` does when it is not within ``timeout``."""
    if not event.wait(timeout):
        pytest.fail(f"gave up after {timeout} s waiting for {what}")


#: Under pytest-timeout's 60 s, so that a gate that gives up fails with its own message.
GATE_WITHIN = 45.0


def fire_timeout_once(monkeypatch: pytest.MonkeyPatch, ready: Callable[[], object], *, what: str,
                      argv_has: str | None = None, within: float = GATE_WITHIN) -> list[float]:
    """Make the timeout of ``process.run`` fire only once ``ready()`` holds (a file the child wrote, an event
    a tool call set), not at a wall-clock time a starved host can pass before the child has got there.
    Returns a list that holds ``time.monotonic()`` of the firing once it happened, for a test to measure the
    grace from. With ``argv_has``, only a call whose argv holds that word is gated; the others run as they
    would. A child that exits first is collected at once, so its exit and output are what the test sees. The
    pipes are not read before the firing: a child that writes more than a pipe holds before it is ready needs
    ``hold_the_clock_until``."""
    real_collect, fired = process._collect, []

    def collect_once_ready(proc, pipes, deadline, job, term_grace=0.0):
        if argv_has is not None and argv_has not in map(str, proc.args):
            return real_collect(proc, pipes, deadline, job, term_grace)
        wait_until(lambda: ready() or proc.poll() is not None, within, what=what, interval=0.05)
        fired.append(time.monotonic())
        return real_collect(proc, pipes, fired[0], job, term_grace)

    monkeypatch.setattr(process, "_collect", collect_once_ready)
    return fired


def fire_timeout_once_written(monkeypatch: pytest.MonkeyPatch, marker: Path, argv_has: str | None = None,
                              within: float = GATE_WITHIN) -> list[float]:
    """``fire_timeout_once`` on the child having written ``marker`` (a file with something in it)."""
    return fire_timeout_once(monkeypatch, lambda: marker.is_file() and marker.read_text(),
                             what=f"{marker} to be written", argv_has=argv_has, within=within)


class _HeldClock:
    """``time`` as ``process`` sees it: ``monotonic()`` stands still until ``ready()`` holds, then runs on from
    there; the rest of the module is the real one."""

    def __init__(self, ready: Callable[[], object], within: float, what: str) -> None:
        self._ready, self._within, self._what = ready, within, what
        self._start, self._lag = time.monotonic(), None

    def monotonic(self) -> float:
        now = time.monotonic()
        if self._lag is None:
            if not self._ready():
                if now - self._start > self._within:
                    pytest.fail(f"gave up after {self._within} s waiting for {self._what}")
                return self._start
            self._lag = now - self._start
        return now - self._lag

    def __getattr__(self, name: str) -> object:
        return getattr(time, name)


def hold_the_clock_until(monkeypatch: pytest.MonkeyPatch, ready: Callable[[], object], *, what: str,
                         within: float = GATE_WITHIN) -> None:
    """Stop ``process``'s clock until ``ready()`` holds: a timeout of ``process.run`` counts from then, and the
    pipes are read meanwhile, so a child can flood them first (``fire_timeout_once`` reads nothing before it
    fires); a child that exits closes them and ends the call. The test fails when ``ready()`` does not hold
    within ``within`` seconds."""
    monkeypatch.setattr(process, "time", _HeldClock(ready, within, what))
