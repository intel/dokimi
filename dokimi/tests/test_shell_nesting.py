# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``context.shell`` reads a line of many nested ``$(`` in time linear in its length (#2305)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from dokimi.context import shell, shell_cases

CASE_SHAPES = {"case": "$( case ", "case in": "$( case x in "}


@pytest.mark.parametrize("line", [
    "echo $( (a) case b)",  # a `case` after a subshell is no command word
    "echo $( case x in y) (echo case in);; esac)",  # nor is one that is an argument inside a subshell of an arm
    "echo $( case w in a) case x in (x) esac ;; esac)",  # an `esac` right after a `(x)` pattern closes its own block
])
def test_a_case_block_leaves_the_substitution_its_own_closer(line: str) -> None:
    assert shell.split_commands(line + " && true") == [(line, "&&"), ("true", "")]


def test_only_the_depth_of_an_open_substitution_is_inside_one() -> None:
    cases = shell_cases.Cases()
    cases.subs = [2, 4]
    assert [d for d in range(1, 6) if cases.in_substitution(d)] == [2, 4]


class _CountingDepths(list[int]):
    """The open ``$(`` depths, counting each entry a lookup or a scan reads."""

    read = 0

    def __getitem__(self, key: Any) -> Any:
        _CountingDepths.read += 1
        return super().__getitem__(key)

    def __iter__(self) -> Iterator[int]:
        for depth in super().__iter__():
            _CountingDepths.read += 1
            yield depth

    def __contains__(self, depth: object) -> bool:
        return any(item == depth for item in self)


@pytest.mark.parametrize("shape", CASE_SHAPES.values(), ids=CASE_SHAPES)
def test_a_case_word_does_not_read_every_open_substitution(shape: str, monkeypatch: pytest.MonkeyPatch) -> None:
    init = shell_cases.Cases.__init__

    def counting(self: shell_cases.Cases) -> None:
        init(self)
        self.subs = _CountingDepths()

    monkeypatch.setattr(shell_cases.Cases, "__init__", counting)
    for n in (500, 1000, 2000):
        monkeypatch.setattr(_CountingDepths, "read", 0)
        line = "echo " + shape * n
        shell.parens(line)
        assert 0 < _CountingDepths.read <= 5 * len(line), n


@pytest.mark.parametrize("shape", CASE_SHAPES.values(), ids=CASE_SHAPES)
def test_the_walk_takes_each_character_a_constant_number_of_times(shape: str, monkeypatch: pytest.MonkeyPatch) -> None:
    steps = [0]
    start = shell_cases.Cases.start

    def counting(self: shell_cases.Cases, text: str, j: int) -> None:
        steps[0] += 1
        start(self, text, j)

    monkeypatch.setattr(shell_cases.Cases, "start", counting)
    for n in (500, 1000, 2000):
        line = "echo " + shape * n
        for read in (shell.parens, shell.tokens, shell.split_commands, shell.write_targets):
            steps[0] = 0
            read(line)
            assert 0 < steps[0] <= 3 * len(line), (read.__name__, n)
