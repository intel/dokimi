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


def test_a_title_of_one_word_is_not_offered() -> None:
    """A title needs two content words, for a Setext heading as for an ATX one."""
    assert headings_as_queries("Alpha\n---\n\n## Beta\n") == []
