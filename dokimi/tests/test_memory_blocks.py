# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The block rules ``memory.store`` blanks an index by: which lines are fences, code, list items, and where a paragraph ends."""

from __future__ import annotations

import pytest

from dokimi.memory.blocks import (
    close_ahead,
    closes_fence,
    fence_opener,
    indented_code,
    paragraph_break,
    resume_comment,
    span_closes_ahead,
    span_end,
)


@pytest.mark.parametrize("line, opener", [("```py", "```"), ("  ~~~~", "~~~~"), ("``` `a`", ""), ("~~~ `x`", "~~~"), ("text", ""), ("    ```", "")])
def test_a_fence_opens_at_three_marks_up_to_three_spaces_in_and_a_backtick_fence_has_no_backtick_in_its_info(line: str, opener: str) -> None:
    assert fence_opener(line) == opener


@pytest.mark.parametrize("line, fence, closes", [
    ("```", "```", True), ("````", "```", True), ("``", "```", False), ("~~~", "```", False), ("``` x", "```", False), ("```", "````", False),
])
def test_a_fence_closes_on_the_same_mark_as_long_with_nothing_after_it(line: str, fence: str, closes: bool) -> None:
    assert closes_fence(line, fence) is closes


@pytest.mark.parametrize("line, span, end", [("a``b``c", "``", 3), ("a`b", "``", -1), ("x ` y", "`", 3), ("a``b", "`", -1)])
def test_a_span_ends_after_the_first_run_of_its_own_length(line: str, span: str, end: int) -> None:
    assert span_end(line, span) == end


def _hidden(lines: list[str]) -> list[bool]:
    in_list = code = False
    out = []
    for i in range(len(lines)):
        in_list, code, hidden = indented_code(lines, i, in_list, code)
        out.append(hidden)
    return out


@pytest.mark.parametrize("lines, hidden", [
    (["    x"], [True]),
    (["    c", "    d"], [True, True]),
    (["a", "    b"], [False, False]),
    (["a", "", "    code"], [False, False, True]),
    (["- a", "    b"], [False, False]),
    (["- a", "", "    b"], [False, False, False]),
    (["- a", "# h", "", "    c"], [False, False, False, True]),
    (["- a", "b", "", "    c"], [False, False, False, False]),
    (["- a", "", "b", "", "    c"], [False, False, False, False, True]),
    (["", "    - a"], [False, True]),
    (["x", "    - a"], [False, False]),
    (["    c", "", "    d"], [True, False, True]),
])
def test_an_indented_line_outside_a_list_item_after_a_blank_line_or_code_is_code(lines: list[str], hidden: list[bool]) -> None:
    assert _hidden(lines) == hidden


def test_a_blank_line_changes_neither_the_list_nor_the_code_state() -> None:
    assert indented_code([""], 0, True, True) == (True, True, False)
    assert indented_code(["  "], 0, False, False) == (False, False, False)


@pytest.mark.parametrize("line, breaks", [
    ("", True), ("   ", True), ("```", True), ("- a", True), ("1. a", True), ("# h", True), ("> q", True),
    ("text", False), ("    # x", False), ("a - b", False),
])
def test_a_paragraph_ends_at_a_blank_line_a_fence_a_list_item_a_heading_or_a_quote(line: str, breaks: bool) -> None:
    assert paragraph_break(line) is breaks


@pytest.mark.parametrize("lines, ahead", [
    (["<!-- a", "b -->"], [True, False]),
    (["<!-- a", "", "b -->"], [False, True, False]),  # the blank line itself is followed by a close, the line above it is cut off
    (["<!-- a", "b", "c -->", "d"], [True, True, False, False]),
    (["-->", "- x"], [False, False]),
    (["a", "- b -->"], [False, False]),
    (["a", "b"], [False, False]),
])
def test_a_close_ahead_is_a_close_later_in_the_same_paragraph(lines: list[str], ahead: list[bool]) -> None:
    assert close_ahead(lines) == ahead


@pytest.mark.parametrize("lines, closes", [
    (["`a", "b`"], True),
    (["`a", "", "b`"], False),
    (["`a", "b``"], False),
    (["`a", "- b`"], False),
    (["`a", "b"], False),
    (["`a"], False),
])
def test_a_span_closes_ahead_on_a_run_of_its_length_within_its_paragraph(lines: list[str], closes: bool) -> None:
    assert span_closes_ahead(lines, 0, "`") is closes


@pytest.mark.parametrize("line, comment, opener, expected", [
    ("", "inline", "", ("", "", "")),
    ("```", "inline", "```", ("```", "", "```")),
    ("", "block", "", (None, "block", "")),
    ("text", "inline", "", (None, "inline", "")),
    ("a --> b", "inline", "", ("      b", "", "")),
    ("a --> b", "block", "```", ("      b", "", "")),
])
def test_a_comment_resumes_on_a_line_until_its_close_and_an_inline_one_ends_at_a_paragraph_break(
    line: str, comment: str, opener: str, expected: tuple[str | None, str, str]
) -> None:
    assert resume_comment(line, comment, opener) == expected
