# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``$(`` ends at its own ``)``, not at the ``)`` of a ``case`` pattern inside it (#1380)."""

from __future__ import annotations

import pytest

from dokimi.repos import probes
from dokimi.repos.environment import risks
from dokimi.repos.l0 import core

CASE_BODY = "case x in x) rm -rf /;; esac"


def test_a_case_pattern_paren_does_not_end_a_double_quoted_substitution() -> None:
    text = f'echo "$({CASE_BODY})" ls'
    assert risks._double_quoted_substitutions(text) == [CASE_BODY]
    assert ["rm", "-rf", "/"] in risks._segments(text)


@pytest.mark.parametrize(
    ("text", "bodies"),
    [
        ('echo "$(echo $(echo a))" ls', ["echo $(echo a)"]),
        ('echo "$(a; (b))" ls', ["a; (b)"]),
        ('echo "$(unclosed" ls', []),
        ('echo "`rm x`" ls', ["rm x"]),
        ('echo "$(rm x)', ["rm x"]),
    ],
)
def test_other_double_quoted_substitutions_are_read_as_before(text: str, bodies: list[str]) -> None:
    assert risks._double_quoted_substitutions(text) == bodies


def test_a_case_pattern_paren_does_not_end_a_substitution_in_a_command_line() -> None:
    assert core._substitutions("echo $(case x in x) echo a;; esac) && rm y") == "echo $_ && rm y"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("echo $(echo $(echo a)) && rm y", "echo $_ && rm y"),
        ("echo $((1+2)) && rm y", "echo $_ && rm y"),
        ("echo $(a; (b)) && rm y", "echo $_ && rm y"),
        ("echo ${a:-b} && rm y", "echo $_ && rm y"),
        ("echo ${a:-${b}} && rm y", "echo $_ && rm y"),
        ("echo ${a:-b && rm y", "echo ${a:-b && rm y"),
        ("echo `a b` && rm y", "echo $_ && rm y"),
        ("echo `a && rm y", "echo `a && rm y"),
        ("echo $(unclosed && rm y", "echo $(unclosed && rm y"),
        ("echo $(a (b) && rm y", "echo $(a (b) && rm y"),
    ],
)
def test_other_substitutions_in_a_command_line_are_read_as_before(text: str, expected: str) -> None:
    assert core._substitutions(text) == expected


def test_a_quoted_paren_does_not_end_a_substitution() -> None:
    assert risks._double_quoted_substitutions('echo "$(echo ")")" ls') == ['echo ")"']
    assert core._substitutions('echo $(echo ")") && rm y') == "echo $_ && rm y"


def test_a_case_pattern_paren_does_not_end_a_substitution_in_a_probe_part() -> None:
    codes, rest = probes._substitutions("echo $(case x in x) echo a;; esac) && rm y")
    assert codes == ["case x in x) echo a;; esac"]
    assert rest == "echo _substitution_ && rm y"
    assert probes._substitutions("echo $(case x in x) echo a") == (["case x in x) echo a"], "echo _substitution_")


def test_a_nested_and_an_unclosed_substitution_in_a_probe_part_are_read_as_before() -> None:
    assert probes._substitutions("echo $(echo $(echo a)) && rm y") == (["echo $(echo a)"], "echo _substitution_ && rm y")
    assert probes._substitutions("echo $(unclosed && rm y") == (["unclosed && rm y"], "echo _substitution_")
