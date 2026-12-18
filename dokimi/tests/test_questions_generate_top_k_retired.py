# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval questions generate`` takes no ``--top-k``: it was resolved and read by nothing (#2000).

The seed topics are extracted from the doc source without a breadth, so the flag, and ``retrieval.top_k`` of the
config read for it, changed nothing there. The flag is retired with no replacement (``cli_flags.RETIRED_FLAGS``).
"""

from __future__ import annotations

import pytest

from dokimi import cli_routes
from dokimi.cli import parse_args
from tests.cli_refusal import refusal

BASE = ["eval", "questions", "generate", "--product", "P", "--personas", "p.json", "--topics", "t.json"]
MESSAGE = "--top-k was removed from `eval questions generate`"


@pytest.mark.parametrize("flag", [["--top-k", "3"], ["--top-k=0"], ["--top-k", "-5"], ["--top-k", "x"]])
def test_the_retired_flag_is_refused_whatever_its_value(flag):
    with refusal() as out:
        parse_args([*BASE, *flag])
    assert out.code == 2 and MESSAGE in out.err and "the flag changed nothing there. Drop it" in out.err


def test_the_old_spelling_of_the_command_is_refused_the_same_way():
    with refusal() as out:
        parse_args(["questions", "generate", "--product", "P", "--personas", "p.json", "--top-k", "3"])
    assert out.code == 2 and MESSAGE in out.err


def test_help_no_longer_names_the_flag(capsys):
    with refusal() as out:
        parse_args([*BASE[:3], "--help"])
    assert out.code == 0 and "--personas" in out.out and "--top-k" not in out.out


def test_the_namespace_holds_no_breadth():
    assert not hasattr(parse_args(BASE), "top_k")


def test_the_flag_stays_on_the_leaves_that_read_it():
    args = parse_args(["arms", "run", "--product", "P", "--questions", "q.json", "--arm", "baseline", "--top-k", "5"])
    assert args.top_k == 5


def test_a_token_after_the_end_of_the_options_is_not_the_flag():
    assert cli_routes.moved_flags_argv([*BASE, "--", "--top-k"]) is None
