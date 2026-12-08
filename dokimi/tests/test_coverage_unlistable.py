# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``python -m dokimi.coverage`` and ``python -m dokimi.config_check`` refuse a ``--tasks-root`` that cannot be listed.

The root is an input: a tasks root that cannot be listed is exit 2 with its name on stderr (#1630), not a PermissionError
traceback and not a root with no tasks. ``config_check`` keeps exit 1 for a registry drift.
"""

from __future__ import annotations

import errno
import os
import runpy

import pytest

from dokimi import config_check, coverage
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.files import InputError
from tests.unlistable_dir import unlistable


def _root(tmp_path):
    root = tmp_path / "tasks"
    task = root / "t1"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[metadata]\ntags = ["onedal"]\n', encoding="utf-8")
    (task / "instruction.md").write_text("x", encoding="utf-8")
    return root


def _message(root):
    return f"cannot list {root}: {os.strerror(errno.EACCES)}"


def test_config_check_exits_2_and_names_a_tasks_root_it_cannot_list(tmp_path, capsys):
    root = _root(tmp_path)
    with unlistable(root):
        code = config_check.main(["--tasks-root", str(root)])
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert captured.out == ""
    assert captured.err == f"Error: {_message(root)}\n"


def test_coverage_exits_2_and_names_a_tasks_root_it_cannot_list(tmp_path, capsys):
    root = _root(tmp_path)
    with unlistable(root):
        code = coverage.main(["--tasks-root", str(root)])
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert captured.out == ""
    assert captured.err == f"Error: {_message(root)}\n"


def test_the_task_tags_of_a_root_that_cannot_be_listed_are_an_input_error(tmp_path):
    root = _root(tmp_path)
    with unlistable(root), pytest.raises(InputError) as raised:
        coverage._task_product_tags(root)
    assert str(raised.value) == _message(root)


def test_a_listable_root_still_reads_its_tags_and_a_missing_one_has_none(tmp_path):
    root = _root(tmp_path)
    assert coverage._task_product_tags(root) == {"t1": {"onedal"}}
    assert coverage._task_product_tags(tmp_path / "absent") == {}


def test_config_check_keeps_exit_0_for_a_listable_root_and_exit_1_for_a_drift(tmp_path, capsys, monkeypatch):
    root = _root(tmp_path)
    assert config_check.main(["--tasks-root", str(root)]) == 0
    monkeypatch.setattr(coverage, "_load_products", lambda path=None: {"demo": {"coverage_status": "covered"}})
    assert config_check.main(["--tasks-root", str(root)]) == EXIT_FAILURE
    assert "demo: coverage_status=covered but no terminal-bench task" in capsys.readouterr().err


def test_config_check_reads_the_questions_root_it_is_given(tmp_path, capsys, monkeypatch):
    root = _root(tmp_path)
    empty = tmp_path / "questions"
    empty.mkdir()
    monkeypatch.setattr(coverage, "_load_products", lambda path=None: {"onedal": {"coverage_status": "covered"}})
    assert config_check.main(["--tasks-root", str(root)]) == 0
    assert config_check.main(["--tasks-root", str(root), "--questions-root", str(empty)]) == EXIT_FAILURE
    assert "onedal: coverage_status=covered but no question set resolves" in capsys.readouterr().err


@pytest.mark.filterwarnings("ignore:'dokimi.coverage' found in sys.modules:RuntimeWarning")
def test_python_m_coverage_exits_2_for_a_tasks_root_it_cannot_list(tmp_path, capsys, monkeypatch):
    root = _root(tmp_path)
    monkeypatch.setattr("sys.argv", ["coverage", "--tasks-root", str(root)])
    with unlistable(root), pytest.raises(SystemExit) as raised:
        runpy.run_module("dokimi.coverage", run_name="__main__")
    assert raised.value.code == EXIT_USAGE
    assert capsys.readouterr().err == f"Error: {_message(root)}\n"


def test_coverage_prints_the_matrix_and_exits_0_for_a_listable_root(tmp_path, capsys):
    assert coverage.main(["--tasks-root", str(_root(tmp_path))]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("| Product | Awareness (questions) | Work (tasks) | Status |")
    assert "no --tasks-root given" not in captured.out
    assert "no --questions-root given" in captured.out


def test_coverage_says_which_roots_it_was_not_given(tmp_path, capsys):
    assert coverage.main(["--questions-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Note: no --tasks-root given; the work half is unresolved." in out
    assert "no --questions-root given" not in out
