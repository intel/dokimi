# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval tasks list`` refuses a ``--tasks-root`` it cannot list as an input error, as ``tasks run --all`` does (#1631)."""

from __future__ import annotations

from dokimi.cli import build_parser
from tests.cli_refusal import refusal
from tests.unlistable_dir import unlistable


def _root(tmp_path):
    root = tmp_path / "tasks"
    task = root / "toy-task"
    task.mkdir(parents=True)
    (task / "instruction.md").write_text("Do it.", encoding="utf-8")
    (task / "task.toml").write_text('[metadata]\ntags = ["toy"]\n', encoding="utf-8")
    return root


def _list(root):
    args = build_parser().parse_args(["eval", "tasks", "list", "--tasks-root", str(root)])
    with refusal() as outcome:
        args.func(args)
    return outcome


def test_a_tasks_root_that_cannot_be_listed_exits_2_naming_it(tmp_path):
    root = _root(tmp_path)
    with unlistable(root):
        outcome = _list(root)
    assert outcome.code == 2
    assert outcome.out == ""
    assert outcome.err.startswith("Error: ") and str(root) in outcome.err
    assert "Traceback" not in outcome.err


def test_a_listable_tasks_root_still_lists_its_tasks(tmp_path):
    outcome = _list(_root(tmp_path))
    assert (outcome.code, outcome.out) == (0, "toy-task\t?\ttoy\n")
