# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which headings ``headings_as_queries`` offers: the heading spans of ``segment`` (#1672, docs/skill-novelty.md)."""

from __future__ import annotations

import pytest

from dokimi.novelty.routing import headings_as_queries


@pytest.mark.parametrize(("body", "want"), [
    ("Alpha beta\n---\n", ["Alpha beta"]),
    ("Alpha beta\n-\n", ["Alpha beta"]),
    ("Alpha beta\ngamma delta\n-------\n", ["Alpha beta gamma delta"]),
    (" ## Alpha beta\n", ["Alpha beta"]),
    ("   ### Alpha beta\n", ["Alpha beta"]),
    ("- item text\n\n  ## Alpha beta\n", ["Alpha beta"]),
    ("```\ncode\n```\nAlpha beta\n---\n", ["Alpha beta"]),
], ids=["setext", "setext_one_dash", "setext_two_lines", "indent1", "indent3", "under_list_item", "after_closed_fence"])
def test_a_level_2_setext_heading_and_an_indented_atx_heading_are_offered(body: str, want: list[str]) -> None:
    """#1672: the heading spans of `segment` give level 2 Setext and indented ATX headings; markdown-it reads them too."""
    assert headings_as_queries(body) == want


@pytest.mark.parametrize("body", [
    "Alpha beta\n===\n",
    "#### Alpha beta\n",
    "# Alpha beta\n",
    "    ## Alpha beta\n",
    "##\u00a0Alpha beta\n",
    "> ## Alpha beta\n",
    "- ## Alpha beta\n",
    "alpha beta\n\n---\nAlpha beta\n",
    "<!--\n## Alpha beta\n-->\n",
    "```\n## Alpha beta\n",
    "```\ncode\n```\n```\n## Alpha beta\n",
], ids=["equals_underline", "level4", "level1", "indent4", "nbsp_after_marks", "quote", "list_marker_line",
        "rule_then_text", "html_comment", "open_fence", "second_fence_open"])
def test_text_that_is_no_level_2_or_3_heading_is_not_offered(body: str) -> None:
    """#1672, docs/skill-novelty.md: level 1 and 4, `=` underlines, code, comments and a no-break space give no query."""
    assert headings_as_queries(body) == []


@pytest.mark.parametrize(("body", "want"), [
    ("## Alpha beta ##\n", ["Alpha beta ##"]),
    ("---\ntitle: x\n---\n## Alpha beta\n", ["Alpha beta"]),
], ids=["closing_marks_stay", "front_matter"])
def test_the_rules_main_had_stay(body: str, want: list[str]) -> None:
    """#1672: closing marks stay in the title, and front matter is no heading."""
    assert headings_as_queries(body) == want


def test_headings_come_in_document_order_when_atx_and_setext_are_mixed() -> None:
    """#1672: the spans are read in order, whatever the heading's spelling."""
    body = "## One two\n\nThree four\n---\n\n### Five six\n\nSeven eight\n-\n"
    assert headings_as_queries(body) == ["One two", "Three four", "Five six", "Seven eight"]


def test_the_limit_cuts_the_list() -> None:
    """The first `limit` titles are offered."""
    body = "## One two\n\nThree four\n---\n\n### Five six\n"
    assert headings_as_queries(body, limit=2) == ["One two", "Three four"]


@pytest.mark.parametrize("body", [
    "- ```\n  ## Alpha beta\n  ```\n",
    "1. ```\n   ## Alpha beta\n   ```\n",
    "- ~~~\n  ## Alpha beta\n  ~~~\n",
    "* ```python\n  ## Alpha beta\n  ```\n",
    "- ````\n  ## Alpha beta\n  ```\n  text\n  ```\n  ## Gamma delta\n  ````\n",
    "- ```\n  ## Alpha beta\n",
    "- ```\n" + "\n" * 10 + "  ## ab cd\n",
    "- ```\n\n\tcode\n  ## ab cd\n",
], ids=["bullet", "ordered", "tilde", "info_string", "shorter_closer_holds", "never_closed", "never_closed_blank_lines",
        "never_closed_tab_line"])
def test_a_fence_opened_on_a_list_marker_line_holds_no_heading(body: str) -> None:
    """docs/skill-novelty.md: a heading inside a fenced code block is not offered, whatever block opened the fence."""
    assert headings_as_queries(body) == []


@pytest.mark.parametrize("opener", ["-    ```", "-\t```", "- \t```", "1.   ```", "1.\t~~~", "-\t ```", "\n  -\t  ```"],
                         ids=["four_spaces", "tab", "space_then_tab", "ordered_three_spaces", "ordered_tab", "tab_and_space",
                              "tab_stop_after_an_indented_marker"])
def test_a_marker_followed_by_up_to_four_columns_opens_a_fence(opener: str) -> None:
    """CommonMark: one to four columns after the marker (a tab goes to the next stop of four) are padding, so the fence holds the heading."""
    assert headings_as_queries(f"{opener}\n  ## Alpha beta\n") == []


@pytest.mark.parametrize("opener", ["-     ```", "-\t  ```", "- \t  ```", "1.     ```", "1.\t   ```", "intro\n\n   -\t  ```"],
                         ids=["five_spaces", "tab_and_two_spaces", "space_tab_two_spaces", "ordered_five_spaces", "ordered_tab_and_three",
                              "tab_stop_after_a_marker_indented_three"])
def test_a_marker_followed_by_five_columns_opens_indented_code_not_a_fence(opener: str) -> None:
    """CommonMark (markdown-it): the backticks are code text of the item, so the heading after them is a query."""
    assert headings_as_queries(f"{opener}\n\n  ## Real heading\n") == ["Real heading"]


LINE_ENDS = ["\n", "\r\n", "\r", "\u2028", "\x0c"]


@pytest.mark.parametrize("nl", LINE_ENDS, ids=["lf", "crlf", "cr", "u2028", "form_feed"])
def test_the_column_of_a_list_marker_is_counted_from_the_start_of_its_line_whatever_ends_the_lines(nl: str) -> None:
    """A marker indented three and a tab at column 4 is five or six columns of padding: indented code, and the heading is a query; the same text gives the same result for every line end `str.splitlines` knows."""
    assert headings_as_queries(f"intro{nl}{nl}   -\t  ```{nl}{nl}  ## Real heading{nl}") == ["Real heading"]
    assert headings_as_queries(f"intro{nl}{nl}   -     ```{nl}{nl}  ## Real heading{nl}") == ["Real heading"]
    assert headings_as_queries(f"intro{nl}{nl}  -\t  ```{nl}  ## Alpha beta{nl}") == []
    assert headings_as_queries(f"intro{nl}{nl}   -    ```{nl}  ## Alpha beta{nl}") == []
    assert headings_as_queries(f"intro{nl}{nl}   -\t ```{nl}{nl}  ## Real heading{nl}") == ["Real heading"]


def test_a_text_of_one_line_that_opens_a_list_fence_has_no_query_and_no_error() -> None:
    """The marker's line starts at offset 0 of a text with no line end at all, and the walk back from the marker stops there."""
    assert headings_as_queries("- ```") == []


def test_a_heading_before_a_list_fence_is_offered_and_one_inside_it_is_not() -> None:
    """The fence is skipped over its own lines only: the heading above it stays a query."""
    assert headings_as_queries("## Real heading\n\n- ```\n  ## Alpha beta\n  ```\n") == ["Real heading"]


def test_a_heading_after_the_closing_line_of_a_list_fence_is_offered() -> None:
    """Where the skip ends: the closing line of the fence. This body holds a second fence, which closes the block `segment` reads from the first closing line; a body without it is #1672's."""
    assert headings_as_queries("- ```\n  ## Alpha beta\n  ```\n  text\n  ```\n## Real one\n") == ["Real one"]


@pytest.mark.parametrize("body", [
    "- ```\ncode\n## Real one\n",
    "- ```\n  code\n\n## Real one\n",
], ids=["unindented_text", "blank_then_unindented"])
def test_a_list_fence_that_nothing_closes_ends_with_its_item(body: str) -> None:
    """CommonMark (markdown-it): an unindented line ends the list item and its fence, so the heading after it is a query."""
    assert headings_as_queries(body) == ["Real one"]


def test_a_sentence_that_starts_like_a_fenced_list_item_opens_no_fence() -> None:
    """Text after a closing `-->` is prose, whatever it starts with: only a list item opens a fence on its marker's line."""
    assert headings_as_queries("<!-- c --> - ```\n\n  ## Real one\n") == ["Real one"]


def test_a_list_item_with_inline_code_opens_no_fence() -> None:
    """A backtick run closed on its own line is inline code, not a fence: the heading after it is offered."""
    assert headings_as_queries("- ```x``` here\n\n## Alpha beta\n") == ["Alpha beta"]


def test_a_title_of_one_word_is_not_offered() -> None:
    """A title needs two content words, for a Setext heading as for an ATX one."""
    assert headings_as_queries("Alpha\n---\n\n## Beta\n") == []
