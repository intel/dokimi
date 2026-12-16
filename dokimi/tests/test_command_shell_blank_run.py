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


@pytest.mark.parametrize("code", ['ls echo "xy"', 'ls  \techo "xy"', 'a; ls echo "xy"', 'x=1 ls printf "xy"'])
def test_an_echo_word_after_another_command_word_is_not_a_command(code):
    assert _blanked(code) == code


@pytest.mark.parametrize("blank", [" ", "\t"])
def test_a_run_of_blanks_is_read_in_linear_time(blank):
    ratio, blanked = growth(lambda k: partial(_blanked, blank * k + "x"), 200)
    assert ratio < GROWTH_LIMIT
    assert blanked == blank * 3200 + "x"
