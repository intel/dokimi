# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""`docs llms-txt` skips the fenced examples CommonMark reads, in block quotes and list items too (#1672 box 4, #2051).

docs/llms-txt.md: "Fenced examples and HTML comments do not satisfy the structure checks", and a fenced example "is
read as CommonMark reads it, in a block quote or a list item too".
"""

from __future__ import annotations

import pytest

from dokimi import llms_txt, markdown_blocks

GOOD = """# Acme API

> Payments for SaaS products.

## When to use

- Subscription billing

## When not to use

- Point of sale: use a terminal vendor

## Docs

- [Quickstart](https://acme.test/quickstart.md): first charge in five minutes
"""
WHEN = "## When to use\n\n- Subscription billing\n"


def _checks(text: str) -> set[str]:
    return {f.check for f in llms_txt.check(text)}


@pytest.mark.parametrize("fenced", [
    "- ```\n  ## When to use\n  ```\n",
    "1. ~~~\n   ## When to use\n   ~~~\n",
], ids=["list-item", "ordered-item-tilde"])
def test_a_section_heading_in_a_list_item_fence_is_no_section(fenced):
    """#1672, #2051: the `## When to use` of a fenced example under a list marker is code, so the file has no such
    section and `check` warns."""
    assert "when_to_use" not in _checks(GOOD)
    assert "when_to_use" in _checks(GOOD.replace(WHEN, fenced))


def test_an_h1_in_a_list_item_fence_is_no_title():
    """#1672, #2051: `# Acme` inside a list item's fence is no title line."""
    text = GOOD.replace("# Acme API\n", "- ```\n  # Acme API\n  ```\n")
    assert [f.line for f in llms_txt.check(text) if f.check == "title"] == [1]


def test_a_quoted_fence_under_the_title_is_no_summary():
    """#1672, #2051: a `>` block that holds only a fenced example is code, not the blockquote summary."""
    text = GOOD.replace("> Payments for SaaS products.\n", "> ```\n> Payments for SaaS products.\n> ```\n")
    assert "summary" in _checks(text)


def test_a_fence_ends_a_comment_opened_in_a_paragraph():
    """#1672, #2051: CommonMark ends a paragraph at a fence line, so a `<!--` opened in it closes nothing across the
    block: the heading after the block is a section, as markdown-it reads it."""
    text = GOOD.replace(WHEN, "Note <!-- draft\n```\nexample\n```\n" + WHEN + "-->\n")
    assert [b.start for b in markdown_blocks.read(text).fences] == [5]
    assert "when_to_use" not in _checks(text)


def test_a_link_after_a_list_item_fence_stays_in_its_list():
    """#1672, #2051: the link pass keeps a fence's lines, so the marker of the item that opens with a fence still
    holds the link after the block in a list, and its missing description is reported."""
    text = GOOD + "\nSee also:\n\n- ```\n  example\n  ```\n  [Guide](https://acme.test/guide.md)\n"
    assert [(f.check, f.line) for f in llms_txt.check(text)] == [("links", 22)]


def test_a_code_span_does_not_run_across_the_end_of_a_fence():
    """#1672, #2051: the code-span scan restarts after a fence's last line, so a backtick in an unclosed fence of a
    nested item (whose end no stop pattern sees) does not pair with one after the block."""
    text = "- a\n  - ~~~\n    x`\n`y` z\n"
    assert llms_txt._structure_lines(text)[0] == ["- a", "", "", "x z", ""]
    assert llms_txt._structure_lines(text, keep_code=True)[1] == set()


def test_the_masked_text_has_the_fences_of_the_normalised_one():
    """#1672, #2051: `_mask_indented_code` replaces `<` and backticks in indented code only, so a fence run inside
    indented code stays code and the fence after it is read where it was."""
    text = "Intro.\n\n    ```\n    <x> `y`\n    ```\n\n```\ncode\n```\n"
    masked = llms_txt._mask_indented_code(text)
    assert masked != text
    assert markdown_blocks.read(masked).fences == markdown_blocks.read(text).fences


@pytest.mark.parametrize("end", ["\f", "\u2028"])
def test_a_form_feed_or_line_separator_ends_no_line_for_either_split(end):
    """#1672, #2051: `_structure_lines` splits at `\\n` and markdown_blocks at `\\r\\n`, `\\r` and `\\n`; on the
    normalised text neither ends a line at a `\\f` or `\\u2028`, so the fence lines are the lines blanked."""
    text = f"# T\n\n```\na{end}```\n## When to use\n```\nafter\n"
    assert llms_txt._structure_lines(text)[0] == ["# T", "", "", "", "", "", "after", ""]
