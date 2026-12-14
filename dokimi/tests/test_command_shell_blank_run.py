# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run of blanks at a command start is read in linear time, and the echo after it is still read (#1847)."""

from __future__ import annotations

from functools import partial

import pytest

from dokimi.external.command_shell import ShellScan, without_printed
from tests.growth_timing import GROWTH_LIMIT, growth


def _blanked(code: str) -> str:
    return without_printed(code, ShellScan())


@pytest.mark.parametrize("blanks", [" ", "\t", " \t \t", "    "])
@pytest.mark.parametrize("before", ["", "a;", "a|", "a\n", "(", "a&&", "if x; then"])
def test_an_echo_after_a_run_of_blanks_is_still_blanked(before, blanks):
    assert _blanked(f'{before}{blanks}echo "xy"') == f'{before}{blanks}echo "  "'


@pytest.mark.parametrize("run", [" ", "\t", " \t ", "  \t\t  "])
def test_a_run_of_blanks_before_other_text_leaves_it_as_it_was(run):
    code = f'a; {run}ls "xy" ; {run}\n{run}$({run}echo "z")'
    assert _blanked(code) == f'a; {run}ls "xy" ; {run}\n{run}$({run}echo " ")'


def test_a_run_of_blanks_is_read_in_linear_time():
    ratio, blanked = growth(lambda k: partial(_blanked, " " * k + "x"), 200)
    assert ratio < GROWTH_LIMIT
    assert blanked == " " * 3200 + "x"
