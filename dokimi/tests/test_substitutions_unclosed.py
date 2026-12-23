# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``l0.core._substitutions`` reads each ``$(`` of a line once, not to the end of the line from every unclosed one (#1830)."""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from dokimi.repos import shell_split
from dokimi.repos.l0 import core
from dokimi.repos.shell_split import substitution_end

SHAPES = {
    "open": "$( ",
    "quoted": '"$( ',
    "arithmetic": "$((",
    "after a closed nest": "$(a $(b)) $( ",
    "quoted after a closed nest": '$(a) "$( ',
    "case": "$(case x in ",
}


def _plain_substitutions(text: str) -> str:
    """``core._substitutions`` as it was: a scan of its own at each ``$(``."""
    out, i, padded = [], 0, text + ")"
    while i < len(text):
        c, end = text[i], 0
        if c == "$" and text.startswith("$(", i):
            end = substitution_end(padded, i + 2)
        elif c == "$" and text.startswith("${", i):
            depth, end = 0, i + 1
            while end < len(text) and (end == i + 1 or depth):
                depth += (text[end] == "{") - (text[end] == "}")
                end += 1
            end = end if depth == 0 else 0
        elif c == "`":
            end = text.find("`", i + 1) + 1
        if 0 < end <= len(text):
            out.append("$_")
            i = end
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _steps(monkeypatch: pytest.MonkeyPatch, text: str) -> int:
    """How many times the scan takes a character (or a word) of ``text`` while ``_substitutions`` reads it."""
    calls = [0]
    step = shell_split._Splitter.step

    def counting(self: shell_split._Splitter, i: int) -> int:
        calls[0] += 1
        return step(self, i)

    monkeypatch.setattr(shell_split._Splitter, "step", counting)
    core._substitutions(text)
    monkeypatch.undo()
    return calls[0]


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
def test_the_scan_reads_a_line_of_unclosed_openers_a_constant_number_of_times_per_character(
    shape: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for n in (500, 1000, 2000):
        text = "echo " + shape * n
        assert _steps(monkeypatch, text) <= 3 * len(text), n


class _CountingStack(list[str]):
    """An open stack that counts the frames read by a scan of it (``in``, a loop): a ``case`` must not cost the depth."""

    read = 0

    def __iter__(self) -> Iterator[str]:
        for frame in super().__iter__():
            _CountingStack.read += 1
            yield frame

    def __contains__(self, frame: object) -> bool:
        return any(item == frame for item in self)


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
def test_the_scan_does_not_read_the_open_stack_whole_at_each_word(shape: str, monkeypatch: pytest.MonkeyPatch) -> None:
    init = shell_split._Splitter.__init__

    def counting(self: shell_split._Splitter, script: str) -> None:
        init(self, script)
        self.opened = _CountingStack()

    monkeypatch.setattr(shell_split._Splitter, "__init__", counting)
    monkeypatch.setattr(_CountingStack, "read", 0)
    text = "echo " + shape * 1000
    core._substitutions(text)
    assert _CountingStack.read <= len(text)


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
@pytest.mark.parametrize("n", [1, 2, 3, 7])
def test_the_result_is_the_one_of_a_scan_from_each_opener(shape: str, n: int) -> None:
    text = "echo " + shape * n
    assert core._substitutions(text) == _plain_substitutions(text)


def test_a_substitution_opened_in_a_quote_after_an_unclosed_one_closes_where_its_own_scan_does() -> None:
    text = '$( "$(x)'
    assert core._substitutions(text) == _plain_substitutions(text) == "$( \"$_"
    found: dict[int, int] = {}
    padded = text + ")"
    assert substitution_end(padded, 2, found) == len(padded)  # the first runs to the end
    assert substitution_end(padded, 6, found) == len('$( "$(x)')  # the second closes at ``x)``
    assert found == {2: len(padded), 6: len('$( "$(x)')}
    assert substitution_end(padded, 6) == found[6]


def test_found_holds_where_the_code_of_each_dollar_paren_starts_and_no_other_open_frame() -> None:
    found: dict[int, int] = {}
    closed = "a (b) $(c)) rest"
    assert substitution_end(closed, 0, found) == len("a (b) $(c))")
    assert found == {0: len("a (b) $(c))"), closed.index("$(") + 2: len("a (b) $(c)")}
    found.clear()
    unclosed = "a (b $(c"
    assert substitution_end(unclosed, 0, found) == len(unclosed)
    assert found == {0: len(unclosed), unclosed.index("$(") + 2: len(unclosed)}  # the ``(`` open at the end has no entry
    found.clear()
    with_case = "$(case x in y) z;; esac) w"
    assert substitution_end(with_case, 2, found) == len("$(case x in y) z;; esac)")
    assert found == {2: len("$(case x in y) z;; esac)")}


@pytest.mark.parametrize("separator", [";", "&&", "||", "\n"])
def test_a_separator_inside_backticks_stays_in_the_part_that_holds_them(separator: str) -> None:
    script = f"cd `printf sub {separator} true` | cat"
    parts = shell_split.split_script(script)
    assert [part.text for part in parts] == [script]
    assert parts[0].in_subshell


def test_the_memo_answers_as_a_scan_of_its_own_at_each_opener_of_every_short_line() -> None:
    pieces = ["$(", "(", ")", '"', "'", "case ", "in ", "x;; ", "esac"]
    for pieces_in_line in range(1, 6):
        for line in map("".join, itertools.product(pieces, repeat=pieces_in_line)):
            padded = line + ")"
            found: dict[int, int] = {}
            for at in sorted(i + 2 for i in range(len(line)) if line.startswith("$(", i)):
                assert substitution_end(padded, at, found) == substitution_end(padded, at), (line, at)
            assert core._substitutions(line) == _plain_substitutions(line), line
