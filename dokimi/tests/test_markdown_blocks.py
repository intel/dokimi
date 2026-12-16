# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""dokimi.markdown_blocks: the blocks of a Markdown document as CommonMark reads them (#1672, step 5).

tests/test_markdown_reference.py compares `read` with the reference on every generated document and Markdown
file of the repository; these tests pin the fields its readers use.
"""

from __future__ import annotations

from dokimi.markdown_blocks import Fence, Heading, lines, read


def test_a_closed_fence_gives_its_info_string_lines_and_content() -> None:
    """A fence's line range holds its opening and closing lines; its body lies between them."""
    blocks = read("text\n\n```python title=x.py\nx = 1\n\ny = 2\n```\nafter\n")
    assert blocks.fences == (Fence(2, 7, "python title=x.py", "x = 1\n\ny = 2\n", True),)
    assert blocks.fences[0].lines == range(2, 7)
    assert blocks.fences[0].body == range(3, 6)
    assert blocks.fenced() == {2, 3, 4, 5, 6}


def test_a_fence_no_closing_line_ends_is_open_and_its_body_runs_to_its_last_line() -> None:
    """An unclosed fence runs to the end of the document, or of its container, and has no closing line."""
    (top,) = read("```sh\nx\ny").fences
    assert (top.lines, top.body, top.closed) == (range(3), range(1, 3), False)
    (quoted,) = read("> ```\n> x\n\nafter\n").fences
    assert (quoted.lines, quoted.body, quoted.content, quoted.closed) == (range(2), range(1, 2), "x\n", False)
    (empty,) = read("```\n").fences
    assert (empty.lines, empty.body, empty.closed) == (range(1), range(1, 1), False)


def test_a_closing_line_with_no_content_before_it_closes_the_fence() -> None:
    """The closing line counts even when the block holds no content line."""
    (fence,) = read("~~~\n~~~\n").fences
    assert (fence.lines, fence.body, fence.content, fence.closed) == (range(2), range(1, 1), "", True)


def test_fences_in_containers_are_read_as_commonmark_does() -> None:
    """A fence in a list item or a block quote is one; a run indented four columns at the top is indented code."""
    (item,) = read("- ```sh\n  echo 1\n  ```\n").fences
    assert (item.lines, item.info, item.content, item.closed) == (range(3), "sh", "echo 1\n", True)
    (quoted,) = read("> ```\n> > x\n> ```\n").fences
    assert (quoted.content, quoted.closed) == ("> x\n", True)
    indented = read("    ```\n    x\n    ```\n")
    assert indented.fences == ()
    assert indented.indented == (range(3),)


def test_headings_and_comment_blocks_by_line() -> None:
    """ATX and Setext headings with level and text; an HTML block that opens with a comment, not another one."""
    blocks = read("# Title #\n\nAlpha beta\n---\n\n<!--\nnote\n-->\n\n<div>\nx\n</div>\n")
    assert blocks.headings == (Heading(0, 1, 1, "Title"), Heading(2, 4, 2, "Alpha beta"))
    assert blocks.comments == (range(5, 8),)
    assert read("# <!-- x --> Title\n\n```\n<!-- y -->\n```\n").comments == ()


def test_lines_are_counted_at_every_line_end() -> None:
    """CRLF and a lone CR end a line, as markdown-it normalises them."""
    (crlf,) = read("a\r\n\r\n```\r\nx\r\n```\r\n").fences
    assert (crlf.lines, crlf.content) == (range(2, 5), "x\n")
    (cr,) = read("a\r\r```\rx\r```\r").fences
    assert cr.lines == range(2, 5)


def test_lines_ends_a_line_where_read_counts_one() -> None:
    """The contract of read: its indices are into lines(text), which ends a line at CRLF, CR and LF only, not at
    the other ends str.splitlines takes (test_lines_are_counted_at_every_line_end pins read's side)."""
    assert lines("a\rb\x0cc\u2028d\r\n```\nx\x85y\n```\n") == ["a", "b\x0cc\u2028d", "```", "x\x85y", "```", ""]
