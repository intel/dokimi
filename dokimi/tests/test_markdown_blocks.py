# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""dokimi.markdown_blocks: the blocks of a Markdown document as CommonMark reads them (#1672, step 5).

tests/test_markdown_reference.py compares `read` with the reference on every generated document and Markdown
file of the repository; these tests pin the fields its readers use.
"""

from __future__ import annotations

from functools import partial

import pytest

from dokimi.markdown_blocks import Fence, Heading, code_spans, fenced_lines, lines, read, read_fences
from tests.growth_timing import GROWTH_LIMIT, growth


def test_a_closed_fence_gives_its_info_string_lines_and_content() -> None:
    """A fence's line range holds its opening and closing lines; its body lies between them."""
    blocks = read("text\n\n```python title=x.py\nx = 1\n\ny = 2\n```\nafter\n")
    assert blocks.fences == (Fence(2, 7, "python title=x.py", "x = 1\n\ny = 2\n", True),)
    assert blocks.fences[0].lines == range(2, 7)
    assert blocks.fences[0].body == range(3, 6)
    assert fenced_lines(blocks.fences) == {2, 3, 4, 5, 6}
    assert blocks.fences[0].content_lines == ["x = 1", "", "y = 2"]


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


def test_blocks_nest_to_99_levels_and_a_deeper_quote_is_dropped_without_an_error() -> None:
    """markdown-it's default stops at 20 levels; the reader allows 99 quotes and drops a deeper one, as the parser
    would past any limit, but it never raises RecursionError."""
    def quoted(depth: int) -> str:
        return ">" * depth + " ```\n" + ">" * depth + " x\n" + ">" * depth + " ```\n"

    assert [f.lines for f in read(quoted(99)).fences] == [range(3)]
    assert read(quoted(100)).fences == ()
    assert read(quoted(5000)).fences == ()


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


def test_content_lines_split_where_lines_does_and_drop_the_empty_rest() -> None:
    (fence,) = read("```\nx = 1\u2028y = 2\x0cz\n\n```\n").fences
    assert fence.content_lines == ["x = 1\u2028y = 2\x0cz", ""]
    (empty,) = read("```\n```\n").fences
    assert empty.content_lines == []


def test_a_fence_in_an_admonition_or_tab_body_is_read_with_its_indentation_removed() -> None:
    """mkdocs-material bodies are indented four columns: with a blank line after the header or none, and nested."""
    blank = read_fences('text\n\n!!! example\n\n    ```python\n    print(1)\n    ```\n\nafter\n')
    assert [(f.start, f.end, f.info, f.content, f.closed) for f in blank] == [(4, 7, "python", "print(1)\n", True)]
    (tight,) = read_fences('=== "Python"\n    ```python\n    x = 1\n    ```\n')
    assert (tight.start, tight.end, tight.content) == (1, 4, "x = 1\n")
    (nested,) = read_fences("??? note\n\n    !!! tip\n        ~~~sh\n        ls\n        ~~~\n")
    assert (nested.start, nested.end, nested.info, nested.content) == (3, 6, "sh", "ls\n")
    (tabbed,) = read_fences("!!! note\n\t```sh\n\tls\n\t```\n")
    assert (tabbed.start, tabbed.content) == (1, "ls\n")
    (open_,) = read_fences("!!! note\n    ```sh\n    ls\n\n\nafter\n")
    assert (open_.start, open_.end, open_.closed) == (1, 3, False)
    assert [(f.start, f.end) for f in read_fences("!!! note\n```sh\nls\n```\n")] == [(1, 4)]


def _nested(levels: int) -> str:
    """A fence inside ``levels`` admonitions, each body indented one tab more."""
    return "".join("\t" * k + "!!! a\n" for k in range(levels)) + "".join("\t" * levels + f"{s}\n" for s in ("```", "x", "```"))


@pytest.mark.parametrize("html", [False, True])
def test_admonition_bodies_are_read_to_99_levels_and_a_deeper_one_is_left_out_without_an_error(html: bool) -> None:
    """#2261: an agent's answer is read, so its depth is no one's choice; `read` stops at the same level of quotes."""
    assert [(f.start, f.end, f.content) for f in read_fences(_nested(99), html=html)] == [(99, 102, "x\n")]
    assert read_fences(_nested(100), html=html) == ()
    beside = read_fences("```\ny\n```\n\n" + _nested(1000), html=html)
    assert [(f.start, f.content) for f in beside] == [(0, "y\n")]


def test_an_indented_fence_that_no_admonition_opens_stays_indented_code() -> None:
    """The header must start a block outside code, and the body ends at the first line indented less."""
    assert read_fences("    ```python\n    x = 1\n    ```\n") == ()
    assert read_fences("text\n!!! note\n    ```sh\n    ls\n    ```\n") == ()
    in_code = read_fences("```\n\n!!! note\n    ```sh\n    ls\n    ```\n```\n")
    assert [(f.start, f.end) for f in in_code] == [(0, 7)]
    after = read_fences("!!! note\n    text\n\n```sh\nls\n```\n")
    assert [(f.start, f.content) for f in after] == [(3, "ls\n")]


def test_a_fence_in_an_html_block_is_read_only_when_asked() -> None:
    """CommonMark takes a fence after <details> with no blank line as HTML; html=True reads it as a fence."""
    text = "Fix.\n<details><summary>patch</summary>\n```diff\n+new line here\n```\n</details>\n"
    assert read_fences(text) == ()
    (fence,) = read_fences(text, html=True)
    assert (fence.start, fence.end, fence.info, fence.content, fence.closed) == (2, 5, "diff", "+new line here\n", True)
    two = read_fences("<div>\n```a\nx\n```\n~~~b\ny\n</div>\n", html=True)
    assert [(f.start, f.end, f.info, f.closed) for f in two] == [(1, 4, "a", True), (4, 7, "b", False)]
    assert read_fences("<div>\n    ```a\nx\n```\n</div>\n", html=True)[0].start == 3
    past_text = read_fences("<!--\n```a`b\n</p>\n```\nx\n```\n\n> ```\n> y\n-->\n", html=True)
    assert [(f.start, f.end) for f in past_text] == [(3, 6)]  # a line that only looks like an opening line hides no fence


def test_many_fences_in_one_html_block_are_read_in_linear_time() -> None:
    """#2261: an agent's answer is read with html=True, so a long <details> must not cost a parse to its end per fence."""
    ratio, found = growth(lambda n: partial(read_fences, "<details>\n" + "```\nx\n```\n" * n + "</details>\n", html=True), 40)
    assert len(found) == 640 and ratio < GROWTH_LIMIT


def test_code_spans_are_those_commonmark_reads_outside_code_blocks() -> None:
    """#2261: a paragraph, a heading, a list item, a quote and a link text hold spans; a line end in one is a space."""
    text = "# Use `a`\n\nThen `` b`c `` and `d\ne`.\n\n- `f`\n\n> [`g`](/u)\n"
    assert code_spans(text) == ["a", "b`c", "d e", "f", "g"]
    assert code_spans("```\n`a`\n```\n\n    `b`\n\n<div>\n`c`\n</div>\n") == []
    assert code_spans("\\`a ``b [x](/`c`) ![`d`](/u)\n") == []
    assert code_spans("[x][`a`]\n\n[`a`]: /u\n") == []
    assert code_spans("[" * 5000 + "`a`") == ["a"]


def test_code_spans_leave_out_the_lines_of_a_fence_commonmark_reads_as_text() -> None:
    """The fence of a tight admonition body is paragraph text to CommonMark: read as a fence, it is no span too."""
    text = "p `z`\n\n!!! note `a`\n    ```sh\n    ls\n    ```\n    or `b`\n"
    assert [f.content for f in read_fences(text)] == ["ls\n"]
    assert code_spans(text, read_fences(text)) == ["z", "a", "b"]
