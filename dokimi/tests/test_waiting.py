# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The condition waits tests use instead of a fixed sleep (``tests/waiting.py``)."""

from __future__ import annotations

import sys
import threading
from types import SimpleNamespace

import pytest

from dokimi import process
from tests import waiting
from tests.waiting import (fire_timeout_once, fire_timeout_once_written, hold_the_clock_until, poll_until,
                           wait_for_event, wait_until)


def test_wait_until_returns_the_value_of_the_call_that_turned_truthy():
    calls = []

    def predicate():
        calls.append(1)
        return "ready" if len(calls) == 3 else None

    assert wait_until(predicate, 30, what="the third call", interval=0) == "ready"
    assert len(calls) == 3


def test_wait_until_fails_at_the_deadline_naming_what_it_waited_for_and_for_how_long():
    with pytest.raises(pytest.fail.Exception) as info:
        wait_until(lambda: False, 0.01, what="the child to print 'up'", interval=0.001)
    assert str(info.value) == "gave up after 0.01 s waiting for the child to print 'up'"


def test_poll_until_returns_false_at_the_deadline_and_true_once_the_predicate_holds():
    assert poll_until(lambda: 0, 0.01, interval=0.001) is False
    assert poll_until(lambda: [1], 30) is True


def test_poll_until_never_sleeps_past_the_deadline_so_a_late_condition_is_not_accepted(monkeypatch):
    clock = [0.0]
    naps: list[float] = []

    def nap(seconds):
        naps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(waiting, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=nap))
    assert poll_until(lambda: clock[0] >= 0.5, 0.01, interval=1) is False
    assert naps == [0.01]


def test_poll_until_does_not_accept_a_condition_reached_while_a_sleep_overshot_the_deadline(monkeypatch):
    clock = [0.0]

    def nap(seconds):
        clock[0] += 0.5

    monkeypatch.setattr(waiting, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=nap))
    assert poll_until(lambda: clock[0] >= 0.5, 0.01, interval=1) is False
    clock[0] = 0.0
    assert poll_until(lambda: clock[0] >= 0.5, 0.6, interval=1) is True
    with pytest.raises(pytest.fail.Exception, match="gave up after"):
        clock[0] = 0.0
        wait_until(lambda: clock[0] >= 0.5, 0.01, what="the clock", interval=1)


def test_poll_until_does_not_accept_a_value_a_slow_later_call_returns_after_the_deadline(monkeypatch):
    clock = [0.0]
    calls = [0]

    def predicate():
        calls[0] += 1
        if calls[0] == 2:
            clock[0] += 0.1
        return calls[0] >= 2

    def nap(seconds):
        clock[0] += seconds

    monkeypatch.setattr(waiting, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=nap))
    assert poll_until(predicate, 0.01, interval=0.005) is False
    calls[0], clock[0] = 0, 0.0
    with pytest.raises(pytest.fail.Exception, match="gave up after"):
        wait_until(predicate, 0.01, what="the slow value", interval=0.005)
    clock[0] = 0.0
    assert poll_until(lambda: clock.__setitem__(0, 5.0) or True, 0.01) is True


def test_wait_for_event_returns_at_once_for_a_set_event():
    event = threading.Event()
    event.set()
    assert wait_for_event(event, 30, what="the worker to start") is None


def test_wait_for_event_fails_naming_what_it_waited_for_when_the_event_is_never_set():
    with pytest.raises(pytest.fail.Exception, match=r"waiting for the worker to start"):
        wait_for_event(threading.Event(), 0.01, what="the worker to start")


_UP = "import pathlib, sys, time; print('up', flush=True); pathlib.Path(sys.argv[1]).write_text('u'); time.sleep(60)"


def test_a_gated_timeout_fires_once_the_child_is_ready_and_only_for_the_gated_call(tmp_path, monkeypatch):
    marker = tmp_path / "up"
    fired = fire_timeout_once_written(monkeypatch, marker, argv_has="gated")
    done = process.run([sys.executable, "-c", _UP, str(marker), "gated"], timeout=0.001, env=process.Env.inherit())
    assert done.timed_out and done.stdout == "up\n" and len(fired) == 1  # 1 ms is over before python starts
    other = process.run([sys.executable, "-c", _UP, str(tmp_path / "other")], timeout=0.001, env=process.Env.inherit())
    assert other.timed_out and len(fired) == 1


def test_a_held_clock_reads_the_pipes_until_the_child_is_ready(tmp_path, monkeypatch):
    flooded = tmp_path / "flooded"
    hold_the_clock_until(monkeypatch, flooded.exists, what="the flood")
    code = ("import pathlib, sys, time; sys.stdout.write('x' * (1 << 20)); sys.stdout.flush(); "
            "pathlib.Path(sys.argv[1]).write_text('f'); time.sleep(60)")  # 1 MiB: far more than a pipe holds
    done = process.run([sys.executable, "-c", code, str(flooded)], timeout=0.001, env=process.Env.inherit(),
                       capture_limit=None)
    assert done.timed_out and done.stdout_bytes == b"x" * (1 << 20)


def test_a_gate_collects_a_child_that_exits_before_it_is_ready(tmp_path, monkeypatch):
    fire_timeout_once_written(monkeypatch, tmp_path / "never", within=30)
    done = process.run([sys.executable, "-c", "raise SystemExit('boom')"], timeout=1, env=process.Env.inherit())
    assert (done.timed_out, done.returncode, done.stderr) == (False, 1, "boom\n")


@pytest.mark.parametrize("hold", [True, False])
def test_a_gate_fails_the_test_naming_what_a_live_child_never_reached(tmp_path, monkeypatch, hold):
    marker = tmp_path / "never"
    if hold:
        hold_the_clock_until(monkeypatch, marker.exists, what="the marker", within=0.5)
    else:
        fire_timeout_once(monkeypatch, marker.exists, what="the marker", within=0.5)
    with pytest.raises(pytest.fail.Exception, match=r"gave up after 0.5 s waiting for the marker"):
        process.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=30, env=process.Env.inherit())
