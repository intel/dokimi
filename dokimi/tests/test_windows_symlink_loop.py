# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A symlink loop on Windows is EINVAL with WinError 1921, not ELOOP (#529): each site that tells a loop
apart from another error reads both the same way."""

from __future__ import annotations

import errno
import os

import pytest

from dokimi.files import InputError, is_symlink_loop


class _WindowsError(OSError):
    """An ``OSError`` as Windows raises it: ``errno`` from the Windows code, which ``winerror`` keeps."""

    winerror: int


def _windows_error(winerror: int) -> OSError:
    exc = _WindowsError(errno.EINVAL, "windows error")
    exc.winerror = winerror
    return exc


def _loop_error(kind: str) -> OSError:
    return OSError(errno.ELOOP, "Too many levels of symbolic links") if kind == "posix" else _windows_error(1921)


LOOPS = pytest.mark.parametrize("kind", ["posix", "windows"])


def test_is_symlink_loop_tells_a_loop_from_every_other_error():
    assert is_symlink_loop(_loop_error("posix")) and is_symlink_loop(_loop_error("windows"))
    assert not is_symlink_loop(_windows_error(123))  # ERROR_INVALID_NAME: also EINVAL, not a loop
    assert not is_symlink_loop(OSError(errno.EINVAL, "invalid argument"))
    assert not is_symlink_loop(OSError(errno.ENOENT, "missing"))


@LOOPS
def test_runs_lookup_reads_a_looping_path_as_absent(tmp_path, monkeypatch, kind):
    from dokimi.runs.scan import lookup

    def stat(path, *args, **kwargs):
        raise _loop_error(kind)

    monkeypatch.setattr(os, "stat", stat)
    assert lookup(tmp_path / "loop") is None


def test_runs_lookup_still_raises_another_windows_error(tmp_path, monkeypatch):
    from dokimi.runs.scan import lookup

    def stat(path, *args, **kwargs):
        raise _windows_error(123)

    monkeypatch.setattr(os, "stat", stat)
    with pytest.raises(OSError) as raised:
        lookup(tmp_path / "bad")
    assert getattr(raised.value, "winerror", None) == 123


@LOOPS
def test_runs_root_that_loops_does_not_exist(tmp_path, monkeypatch, kind):
    from dokimi.runs.scan import RunsRoot

    def stat(path, *args, **kwargs):
        raise _loop_error(kind)

    monkeypatch.setattr(os, "stat", stat)
    assert RunsRoot(tmp_path / "results", from_env=False).exists() is False


@LOOPS
def test_routing_out_that_loops_is_refused_as_a_loop(tmp_path, monkeypatch, kind):
    from dokimi.commands.novelty_routing_inputs import checked_out_path

    out = tmp_path / "routing.json"
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(out):
            raise _loop_error(kind)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    with pytest.raises(InputError, match="is a symlink loop"):
        checked_out_path(str(out), "routing")
