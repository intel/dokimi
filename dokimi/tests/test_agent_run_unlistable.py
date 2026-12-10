# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1625: a trace under a directory the container left unlistable is an error naming it, not no trace."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from dokimi.agent_run.adapters import Unavailable
from dokimi.agent_run.container import _trace
from tests.unlistable_dir import unlistable

_DONE = "\n".join([
    json.dumps({"type": "assistant", "message": {"id": "m1", "role": "assistant", "content": [{"type": "text", "text": "DONE"}]}}),
    json.dumps({"type": "result", "result": "DONE", "is_error": False}),
]) + "\n"


def _out(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    return out


def test_a_trace_under_a_directory_that_cannot_be_listed_is_an_error_naming_it(tmp_path):
    root = tmp_path / "root"
    (root / "sub" / "deep").mkdir(parents=True)
    (root / "sub" / "deep" / "solver.jsonl").write_text(_DONE)
    out = _out(tmp_path)
    assert _trace(root, out, [])[:2] == ("solver.jsonl", True)
    with unlistable(root / "sub"), pytest.raises(Unavailable) as err:
        _trace(root, out, [])
    assert str(err.value).startswith(f"cannot list {root / 'sub'}: ")


def test_a_found_trace_stands_beside_a_directory_that_cannot_be_listed(tmp_path):
    root = tmp_path / "root"
    (root / "work" / "x").mkdir(parents=True)
    (root / "solver.jsonl").write_text(_DONE)
    out = _out(tmp_path)
    with unlistable(root / "work" / "x"):
        assert _trace(root, out, [])[:2] == ("solver.jsonl", True)
    assert (out / "solver.jsonl").read_text() == _DONE


def test_no_trace_beside_several_unlistable_directories_is_an_error_naming_one_of_them(tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "c").mkdir()
    (root / "c" / "claude-code.txt").write_text(_DONE)
    out = _out(tmp_path)
    with unlistable(root / "a"), unlistable(root / "b"):
        assert _trace(root, out, [])[:2] == ("claude-code.txt", True)
        (root / "c" / "claude-code.txt").unlink()
        with pytest.raises(Unavailable) as err:
            _trace(root, out, [])
    assert str(err.value).startswith((f"cannot list {root / 'a'}: ", f"cannot list {root / 'b'}: "))


def test_a_listing_error_that_names_no_path_is_reported_against_the_root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()

    def refuse(_root, onerror=None):
        onerror(PermissionError(13, "Permission denied"))
        return iter(())

    monkeypatch.setattr("dokimi.agent_run.container.os.walk", refuse)
    with pytest.raises(Unavailable) as err:
        _trace(root, _out(tmp_path), [])
    assert str(err.value).startswith(f"cannot list {root}: ")


def test_a_root_that_cannot_be_listed_is_an_error_naming_it(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "solver.jsonl").write_text(_DONE)
    with unlistable(root), pytest.raises(Unavailable) as err:
        _trace(root, _out(tmp_path), [])
    assert str(err.value).startswith(f"cannot list {root}: ")


def test_a_listable_tree_gives_the_same_trace_and_a_missing_trace_gives_none(tmp_path):
    root = tmp_path / "root"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "trajectory.json").write_text("{")
    (root / "a" / "claude-code.txt").write_text(_DONE)
    out = _out(tmp_path)
    assert _trace(root, out, [])[:2] == ("claude-code.txt", True)
    assert (out / "claude-code.txt").read_text() == _DONE
    (root / "solver.jsonl").write_text(_DONE.replace("DONE", "not yet"))
    assert _trace(root, out, [])[:2] == ("solver.jsonl", False)
    empty = tmp_path / "empty"
    (empty / "sub").mkdir(parents=True)
    assert _trace(empty, out, []) == (None, None, False)


def test_a_trace_behind_a_linked_directory_is_not_found(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "solver.jsonl").write_text(_DONE)
    (root / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    assert _trace(root, _out(tmp_path), []) == (None, None, False)


def test_the_tree_is_walked_once_however_many_directories_cannot_be_listed(tmp_path, monkeypatch):
    root = tmp_path / "root"
    for i in range(5):
        (root / f"d{i}").mkdir(parents=True)
    (root / "solver.jsonl").write_text(_DONE)
    calls: list[str] = []
    real = os.scandir

    def counted(path):
        calls.append(os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", counted)
    with unlistable(root / "d0"), unlistable(root / "d1"), unlistable(root / "d2"):
        assert _trace(root, _out(tmp_path), [])[:2] == ("solver.jsonl", True)
    assert calls.count(os.fspath(root)) == 1
