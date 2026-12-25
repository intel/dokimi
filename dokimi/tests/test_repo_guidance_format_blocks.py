# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The headings `guidance:format=xml` turns into sections are CommonMark's (#2212).

`guidance_format` takes the code and HTML blocks from `dokimi.markdown_blocks.read`. Each expected value is
markdown-it's, through the reference check (`discrepancies`), and `restore` gives every document back exactly.
docs/benchmarking-and-comparison.md: "A heading line is read as CommonMark reads it: inside a code fence, indented
code or an HTML block (a comment, or a `<div>` line with the heading right under it) it is body text, and a fence
line inside an HTML block hides no heading after the block."
"""

from __future__ import annotations

import re

import pytest

from dokimi.repos import guidance_format
from dokimi.repos.guidance_format import restore, to_format
from tests import markdown_reference as ref

GUIDANCE = "repos.guidance_format.to_format"


def _sections(text: str) -> list[str]:
    return re.findall(r'title="([^"]*)"', to_format(text, "xml"))


# CommonMark 4.6: an HTML block of each start condition with a heading line inside it, and a heading after its end (the
# line that holds the end marker for 1 to 5, a blank line for 6 and 7).
HEADING_IN_HTML = {
    "1-script": "<script>\n# In\n</script>\n# Out\n",
    "1-pre": "<pre>\n# In\n\n# In too\n</pre>\n# Out\n",
    "1-style": "<style>\n# In\n</style>\n# Out\n",
    "1-textarea": "<textarea>\n# In\n</textarea>\n# Out\n",
    "2-comment": "<!--\n# In\n-->\n# Out\n",
    "3-processing": "<?php\n# In\n?>\n# Out\n",
    "4-declaration": "<!DOCTYPE html\n# In\n>\n# Out\n",
    "5-cdata": "<![CDATA[\n# In\n]]>\n# Out\n",
    "6-block-tag": "<div>\n# In\n\n# Out\n",
    "6-closing-block-tag": "</table>\n# In\n\n# Out\n",
    "7-open-tag": '<span class="a">\n# In\n\n# Out\n',
    "7-closing-tag": "</span>\n# In\n\n# Out\n",
}


@pytest.mark.parametrize("text", list(HEADING_IN_HTML.values()), ids=list(HEADING_IN_HTML))
def test_a_heading_line_inside_an_html_block_is_body_text_and_the_one_after_its_end_a_section(text: str) -> None:
    """#2212: a heading line inside an HTML block of any start condition gets no section; the first heading after the
    block's end does."""
    assert _sections(text) == ["Out"]
    assert ref.discrepancies(GUIDANCE, text) == []
    assert restore(to_format(text, "xml")) == text


FENCE_IN_HTML = {
    "1-script": "<script>\n```\n</script>\n# Out\n",
    "2-comment": "<!--\n~~~\n-->\n# Out\n",
    "3-processing": "<?php\n```\n?>\n# Out\n",
    "4-declaration": "<!DOCTYPE html\n```\n>\n# Out\n",
    "5-cdata": "<![CDATA[\n```\n]]>\n# Out\n",
    "6-block-tag": "<div>\n```\n</div>\n\n# Out\n",
    "7-open-tag": '<span class="a">\n~~~\n\n# Out\n',
}


@pytest.mark.parametrize("text", list(FENCE_IN_HTML.values()), ids=list(FENCE_IN_HTML))
def test_a_fence_line_inside_an_html_block_hides_no_heading_after_the_block(text: str) -> None:
    """#2212: a fence line inside an HTML block opens no fence, so the heading after the block is a section."""
    assert _sections(text) == ["Out"]
    assert ref.discrepancies(GUIDANCE, text) == []
    assert restore(to_format(text, "xml")) == text


@pytest.mark.parametrize(("text", "sections"), [
    ("a\rb\n# H\n", ["H"]),
    ("a\rb\rc\n\n# H\n## I\n", ["H", "I"]),
    ("# A\r# B\n# C\n", ["C"]),
], ids=["cr-above", "two-crs-above", "cr-in-a-heading-line"])
def test_a_lone_cr_above_a_heading_moves_no_section(text: str, sections: list[str]) -> None:
    """#2212: the block reader ends a line at a lone CR, the rendering at LF only; each heading is mapped to its LF
    line, so the one after a CR is still a section, and a line that holds a CR is none."""
    assert _sections(text) == sections
    assert restore(to_format(text, "xml")) == text


@pytest.mark.parametrize(("text", "sections"), [
    ("\n# H\n", ["H"]),
    ("\n\n# H\n\n## I\n", ["H", "I"]),
], ids=["one-blank-line-first", "two-blank-lines-first"])
def test_a_heading_after_blank_lines_at_the_top_is_a_section(text: str, sections: list[str]) -> None:
    """#2212: each heading is mapped to its line from the start of the document, a line break at offset 0 counted."""
    assert _sections(text) == sections
    assert ref.discrepancies(GUIDANCE, text) == []
    assert restore(to_format(text, "xml")) == text


@pytest.mark.parametrize(("text", "sections"), [
    ("para\n<span>\n# H\n", ["H"]),
    ("para\n<span>\n```\n# In\n```\n# H\n", ["H"]),
    ("para\n<div>\n# In\n\n# H\n", ["H"]),
], ids=["tag-under-prose-then-heading", "tag-under-prose-then-fence", "block-tag-interrupts-prose"])
def test_an_open_tag_line_under_prose_opens_no_html_block(text: str, sections: list[str]) -> None:
    """#2212: condition 7 cannot interrupt a paragraph, so a tag line under prose is prose and the heading and fence
    after it are read as such; a block tag (condition 6) does interrupt one."""
    assert _sections(text) == sections
    assert ref.discrepancies(GUIDANCE, text) == []
    assert restore(to_format(text, "xml")) == text


def test_the_line_of_each_heading_is_found_by_a_search_of_the_line_ends_not_a_count_from_the_top(monkeypatch) -> None:
    """A count of the line feeds before each heading rescans the file once per heading, so a file of many headings costs
    its size times their number; the line ends are listed once and each heading's line is a bisect in that list."""
    calls: list[int] = []
    real = guidance_format.bisect.bisect_left

    def spy(feeds, offset):
        calls.append(len(feeds))
        return real(feeds, offset)

    monkeypatch.setattr(guidance_format.bisect, "bisect_left", spy)
    text = "".join(f"# H{k}\nbody {k}\n" for k in range(50))
    rendered = to_format(text, "xml")
    assert rendered.count("<section ") == 50
    assert restore(rendered) == text
    assert calls == [100] * 50
