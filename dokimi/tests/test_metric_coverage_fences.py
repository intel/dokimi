# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The static coverage metric reads structure outside code, and counts fences by markdown rules."""

from __future__ import annotations

from dokimi.metrics import coverage


def test_comment_lines_in_a_code_block_are_not_headings():
    doc = "```bash\n# install\n## build\n# run\n```\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_real_headings_around_a_block_still_count():
    doc = "# Title\n\n```py\n# note\n```\n\n## Next\n"
    assert coverage._count_headings_and_blocks(doc) == (2, 1)


def test_tilde_fence_counts_as_a_block():
    doc = "~~~sh\n# comment\n~~~\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_shorter_fence_inside_a_longer_one_does_not_close_it():
    doc = "````md\n```\n# inside\n```\n````\n# After\n"
    assert coverage._count_headings_and_blocks(doc) == (1, 1)


def test_fence_nested_in_a_list_item_counts_as_a_block():
    doc = "1. step\n\n    ```bash\n    # comment\n    ls\n    ```\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_unclosed_fence_is_not_a_block_and_hides_later_hashes():
    doc = "# Top\n```bash\n# not a heading\n"
    assert coverage._count_headings_and_blocks(doc) == (1, 0)


def test_score_ignores_hash_comments_in_code():
    padded = "```bash\n" + "# step\n" * 6 + "```\n"
    real = "# a\n# b\n# c\n# d\n# e\n# f\n"
    assert coverage.score(padded) < coverage.score(real)


def test_form_feed_in_a_code_line_does_not_start_a_new_line():
    doc = "```bash\ns = 'a\x0c```\n# inside\n```\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_bare_carriage_return_ends_a_line():
    doc = "# a\r# b\r\n```bash\r# c\r```\r## d"
    assert coverage._count_headings_and_blocks(doc) == (3, 1)


def test_closing_fence_must_use_the_same_character():
    doc = "```bash\n~~~\n# inside\n```\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_text_after_a_closing_fence_keeps_the_block_open():
    doc = "```bash\n``` trailing\n# inside\n```\n"
    assert coverage._count_headings_and_blocks(doc) == (0, 1)


def test_backtick_in_the_info_string_is_not_a_fence():
    doc = "```bash`x\n# heading\n"
    assert coverage._count_headings_and_blocks(doc) == (1, 0)


def test_fences_are_read_as_commonmark_does_in_a_quote_and_after_four_spaces():
    """#1672: a fence in a block quote is a block; a run indented four columns at the top is indented code."""
    assert coverage.fenced_lines(["> ```", "> # x", "> ```", "after"]) == ([True, True, True, False], 1)
    assert coverage.fenced_lines(["    ```", "    x", "    ```"]) == ([False, False, False], 0)
    assert coverage.fenced_lines(["```", "x", "    ```", "y"]) == ([True, True, True, True], 0)


def test_a_fence_in_an_admonition_or_tab_is_a_block_and_its_hashes_are_code():
    """mkdocs-material bodies are indented four columns; their fences count, the rest of the indented text is not code."""
    assert coverage._count_headings_and_blocks("!!! example\n\n    ```python\n    # note\n    ```\n") == (0, 1)
    assert coverage.fenced_lines(['=== "Python"', "    ```py", "    x", "    ```", "after"]) == (
        [False, True, True, True, False], 1)


def test_a_hash_run_is_a_heading_only_before_whitespace_or_the_end():
    assert coverage._count_headings_and_blocks("#hashtag\n#\n# Title\n") == (2, 0)
