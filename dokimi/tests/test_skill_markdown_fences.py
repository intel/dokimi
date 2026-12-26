# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The fenced code blocks `skill check` and `catalog check` leave out of the link and heading checks are CommonMark's
(#2211, #2213, #2214).

`skill_markdown.fenced_view` takes them from `dokimi.markdown_blocks.read`. Each expected value is markdown-it's:
`reference()` gives the fence lines, and `discrepancies` compares the lines `fenced_view` drops with them.
docs/external-content.md: "The link and path checks read a code fence as CommonMark reads it: in a block quote or a list
item too (`` - > ``` `` opens one), never inside an HTML block (a fence line right under `<div>` is a line of the block)
or an indented code block, a tab counting to the next multiple of four columns."
"""

from __future__ import annotations

import pytest

from dokimi.external.finding_lines import link_line
from dokimi.external.skill_markdown import fenced_view, link_pieces, link_view, outside_fences
from tests import markdown_reference as ref

FENCED_VIEW = "external.skill_markdown.fenced_view"


def _agrees(text: str, fence_lines: set[int]) -> None:
    assert ref.reference(text)["fence_any"] == fence_lines, "the document does not test what it says"
    assert ref.discrepancies(FENCED_VIEW, text) == []


def test_a_fence_line_inside_an_html_block_is_a_line_of_the_block() -> None:
    """#2211: CommonMark reads the four lines as one HTML block, which ends at a blank line: no fence, so no line is
    dropped. The link checks read none of them, since the text of the block is no link (#2290)."""
    text = "<div>\n```\n[a](b.md)\n</div>\n"
    assert outside_fences(text) == ["<div>", "```", "[a](b.md)", "</div>"]
    assert link_pieces([line for _, line in link_view(text)])[0] == []


# CommonMark 4.6: an HTML block of each start condition, a fence line inside it, and a fence after its end (the line
# that holds the end marker for 1 to 5, a blank line for 6 and 7).
HTML_BLOCKS = {
    "1-script": ("<script>\n```\nx\n</script>\n```\ny\n```\n", {4, 5, 6}),
    "1-pre": ("<pre>\n```\n</pre>\n```\ny\n```\n", {3, 4, 5}),
    "1-style": ("<style>\n~~~\n</style>\n~~~\ny\n~~~\n", {3, 4, 5}),
    "1-textarea": ("<textarea>\n```\n\n```\n</textarea>\n```\ny\n```\n", {5, 6, 7}),
    "2-comment": ("<!--\n```\n-->\n```\ny\n```\n", {3, 4, 5}),
    "3-processing": ("<?php\n```\n?>\n```\ny\n```\n", {3, 4, 5}),
    "4-declaration": ("<!DOCTYPE html\n```\n>\n```\ny\n```\n", {3, 4, 5}),
    "5-cdata": ("<![CDATA[\n```\n]]>\n```\ny\n```\n", {3, 4, 5}),
    "6-block-tag": ("<div>\n```\nx\n\n```\ny\n```\n", {4, 5, 6}),
    "6-closing-block-tag": ("</table>\n~~~\n\n~~~\ny\n~~~\n", {3, 4, 5}),
    "7-open-tag": ('<span class="a">\n```\nx\n\n```\ny\n```\n', {4, 5, 6}),
    "7-closing-tag": ("</span>\n```\n\n```\ny\n```\n", {3, 4, 5}),
    "7-no-interrupt": ("para\n<span>\n```\nx\n```\n", {2, 3, 4}),
}


@pytest.mark.parametrize(("text", "fence_lines"), list(HTML_BLOCKS.values()), ids=list(HTML_BLOCKS))
def test_no_fence_opens_inside_an_html_block_and_one_opens_after_its_end(text: str, fence_lines: set[int]) -> None:
    """#2211: a fence line inside an HTML block of any start condition is a line of the block; after the block ends a
    fence opens. Condition 7 cannot interrupt a paragraph, so a tag line under prose is prose and the fence opens."""
    _agrees(text, fence_lines)


@pytest.mark.parametrize(("text", "view"), [
    ("> ```\n> x\nafter\n", [(-1, ""), (2, "after")]),
    ("```\nx\n", [(-1, "")]),
    ("```\nx\n```\n", [(-1, ""), (-1, "")]),
], ids=["ended-by-its-quote", "unclosed-at-the-end", "closed"])
def test_a_blank_line_stands_after_a_closed_fence_only(text: str, view: list[tuple[int, str]]) -> None:
    """#2211: a fence its container or the end of the file ends gets a blank line before it and none after it; a fence
    a closing run ends gets one after it too, as before the move."""
    assert fenced_view(text) == view


def test_a_fence_opened_after_a_quote_marker_on_a_list_items_line_is_code() -> None:
    """#2213: `` - > ``` `` opens a fence in the quote of the item, so its lines are dropped and the link inside it is not
    read as a link."""
    text = "- > ```\n  > [a](b.md)\n  > ```\n"
    assert fenced_view(text) == [(-1, ""), (-1, "")]
    assert link_pieces(outside_fences(text))[0] == []


@pytest.mark.parametrize("text", [
    ">" * 25 + " ```\n" + ">" * 25 + " [x](m.md)\n" + ">" * 25 + " ```\n",
    "".join("  " * k + "- item\n" for k in range(30)) + "  " * 30 + "```\n" + "  " * 30 + "[x](m.md)\n" + "  " * 30 + "```\n",
], ids=["25-quotes", "30-list-items"])
def test_a_fence_nested_deeper_than_markdown_its_default_limit_still_drops_its_link(text: str) -> None:
    """A quote or list nested past markdown-it's default 20 levels is still a block, so the link in its fence is code."""
    assert not any("[x](m.md)" in line for line in outside_fences(text))


@pytest.mark.parametrize(("text", "fence_lines"), [
    ("- > ```\n  > [a](b.md)\n  > ```\n", {0, 1, 2}),
    ("1. > ~~~\n   > [a](b.md)\n   > ~~~\n", {0, 1, 2}),
    ("* > ````md\n  > ```\n  > ````\n[a](b.md)\n", {0, 1, 2}),
    ("- > ```\n  > x\n\n[a](b.md)\n", {0, 1}),
], ids=["bullet-backticks", "ordered-tildes", "longer-run-holds-shorter", "unclosed-ends-with-its-quote"])
def test_a_quoted_fence_on_a_list_items_line_is_the_fence_markdown_it_reads(text: str, fence_lines: set[int]) -> None:
    """#2213: a bullet or an ordered marker, then a quote marker, then a fence run: the fence closes on a run as long in
    the same quote, or ends with its quote."""
    _agrees(text, fence_lines)


@pytest.mark.parametrize(("text", "view"), [
    ("> \t```\n> [a](b.md)\n> \t```\n", [(-1, ""), (-1, "")]),
    ("> ```\n> x\n> \t```\n> after\n", [(-1, ""), (-1, ""), (-1, ""), (3, "after")]),
    ("\t> ```\n\t> [a](b.md)\n\t> ```\n", [(0, "\t> ```"), (1, "\t> [a](b.md)"), (2, "\t> ```")]),
], ids=["tab-after-the-marker-opens", "tab-before-a-closing-run-closes", "tab-before-the-marker-is-indented-code"])
def test_a_tab_around_a_quote_marker_counts_to_the_next_multiple_of_four_columns(
        text: str, view: list[tuple[int, str]]) -> None:
    """#2214: after `> ` a tab is two columns of indentation, so a fence opens and closes there and the line after
    the closing run is kept; before `>` a tab is four columns, so the lines are indented code, kept as written with
    no quote marker taken off."""
    assert fenced_view(text) == view


@pytest.mark.parametrize(("text", "fence_lines"), [
    ("> \t```\n> x\n> \t```\nafter\n", {0, 1, 2}),
    (">\t~~~\n>\tx\n>\t~~~\n", {0, 1, 2}),
    ("> ```\n> x\n> \t```\n> after\n", {0, 1, 2}),
    ("\t> ```\n\t> x\n\t> ```\n", set()),
    (" \t> ```\n \t> x\n", set()),
    ("   > ```\n   > x\n   > ```\n", {0, 1, 2}),
    ("- ```\n  x\n\t```\nafter\n", {0, 1, 2}),
], ids=["space-tab-after-marker", "tab-right-after-marker", "space-tab-before-closer", "tab-before-marker",
        "space-tab-before-marker", "three-spaces-before-marker", "tab-before-a-list-items-closer"])
def test_a_tab_around_a_quote_marker_reads_as_markdown_it_reads_it(text: str, fence_lines: set[int]) -> None:
    """#2214: a tab before and after a quote marker, and before a closing run, against markdown-it."""
    _agrees(text, fence_lines)


def test_a_line_indented_by_a_tab_before_its_quote_marker_is_no_quote() -> None:
    """#2214: `\\t>` and ` \\t>` start four columns in, past the three a marker may sit at, so the line keeps its `>`
    and opens no quote depth; three spaces before `>` are a marker."""
    assert fenced_view("a\n\t> b\n \t> c\n   > d\n") == [(0, "a"), (1, "\t> b"), (2, " \t> c"), (-1, ""), (3, "d")]


def test_a_tab_after_a_quote_marker_counts_from_its_own_column() -> None:
    """A tab after `> ` runs from column 2 to 4, so the inner `>` has two columns of indentation and is a marker, and
    its reference definition is read; a second tab reaches column 8, past the three a marker may sit at."""
    text = "> \t> [guide]: references/missing.md\n"
    assert fenced_view(text) == [(-1, ""), (0, "[guide]: references/missing.md")]
    assert link_pieces(outside_fences(text))[0] == ["references/missing.md"]
    assert fenced_view("> \t\t> [g]: a.md\n") == [(-1, ""), (0, "\t\t> [g]: a.md")]
    assert fenced_view(">\t > [g]: a.md\n") == [(-1, ""), (0, "[g]: a.md")]
    assert fenced_view(">\t  > [g]: a.md\n") == [(-1, ""), (0, "  > [g]: a.md")]
    assert fenced_view("> \t > [g]: a.md\n") == [(-1, ""), (0, "[g]: a.md")]
    assert fenced_view("> \t  > [g]: a.md\n") == [(-1, ""), (0, "\t  > [g]: a.md")]
    assert fenced_view(">a\n") == [(-1, ""), (0, "a")]


@pytest.mark.parametrize("name", sorted(ref.LINE_BREAK_DOCUMENTS))
def test_the_lines_fenced_view_drops_are_the_fence_lines_of_markdown_it_after_any_line_break(name: str) -> None:
    """#2211: `fenced_view` gives indices into `splitlines()` and the block reader counts CR LF, CR and LF only; a
    lone CR, a form feed, a vertical tab, U+001C, U+0085 or U+2028 moves no fence onto another line."""
    assert ref.discrepancies(FENCED_VIEW, ref.LINE_BREAK_DOCUMENTS[name]) == []


@pytest.mark.parametrize(("text", "view"), [
    ("a\x0cb\n```\nx\n```\n[l](c.md)\n", [(0, "a"), (1, "b"), (-1, ""), (-1, ""), (5, "[l](c.md)")]),
    ("a\u2028b\n> ```\n> x\n> ```\n> [l](c.md)\n", [(0, "a"), (1, "b"), (-1, ""), (-1, ""), (-1, ""), (5, "[l](c.md)")]),
    ("```\nx\x0cy\n```\n[l](c.md)\n", [(-1, ""), (-1, ""), (4, "[l](c.md)")]),
], ids=["form-feed", "line-separator-then-quote", "form-feed-in-fence"])
def test_fenced_view_indexes_the_pieces_of_splitlines(text: str, view: list[tuple[int, str]]) -> None:
    """#2211: an index is the piece's in `splitlines()`, so a form feed or a line separator, which cut a line in
    two, shift the lines after it by one; every piece of a fence line is dropped."""
    assert fenced_view(text) == view


@pytest.mark.parametrize("end", ["\x0c", "\x0b", "\x1c", "\x85", "\u2028"])
def test_a_link_after_a_line_break_python_knows_is_found_on_its_line_of_the_file(end: str) -> None:
    """#2211: `finding_lines` turns the indices of `fenced_view` into the 1-based line a finding prints: the link on
    line 9 of the file is on line 9, whatever splits a line above it, and the one in the fence is not read."""
    text = f"---\nname: x\ndescription: y\n---\na{end}b\n```\n[no](fenced.md)\n```\n[l](c.md)\n"
    assert link_line(text, "c.md") == 9
    assert link_line(text, "fenced.md") is None
