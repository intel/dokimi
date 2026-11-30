# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The inputs concept's move (issue #94 F1b): `evaluate --custom-questions` is `--questions`."""

from __future__ import annotations

import pytest

from dokimi import cli, cli_flags, cli_routes
from dokimi.cli import build_parser

_OLD = ["evaluate", "--product", "p", "--description", "d", "--custom-questions", "q.json"]
_NEW = ["evaluate", "--product", "p", "--description", "d", "--questions", "q.json"]


def test_the_migration_registry_contains_the_move():
    assert cli_flags.FlagMove("--custom-questions", "--questions", leaves=(("evaluate",),)) in cli_flags.FLAG_MOVES


def test_the_old_spelling_stays_banned():
    inputs = next(c for c in cli_flags.CONCEPTS if c.name == "inputs")
    assert "--custom-questions" in inputs.banned


def test_the_old_spelling_tombstones_with_the_new_argv(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(_OLD)
    assert exc.value.code == 2
    text = capsys.readouterr().err
    assert text.startswith("moved: dokimi ")
    assert "dokimi evaluate --product p --description d --questions q.json" in text


def test_the_new_spelling_is_not_moved():
    assert cli_routes.moved_flags_argv(_NEW) is None


def test_the_old_spelling_is_not_moved_on_another_leaf():
    assert cli_routes.moved_flags_argv(["arms", "run", "--custom-questions", "q.json"]) is None


def test_the_new_spelling_keeps_the_destination_of_the_old_one():
    assert build_parser().parse_args(_NEW).custom_questions == "q.json"


def test_the_help_does_not_show_the_old_name(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["evaluate", "--help"])
    usage = capsys.readouterr().out
    assert "--questions FILE" in usage
    assert "CUSTOM_QUESTIONS" not in usage
