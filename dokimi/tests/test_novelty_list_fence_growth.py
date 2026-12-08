# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``headings_as_queries`` reads list items that open a fence in one pass over the text (#1672)."""

from __future__ import annotations

from functools import partial

import pytest

from dokimi.novelty.routing import headings_as_queries
from dokimi.novelty.spans import list_fence_end, segment
from tests.growth_timing import GROWTH_LIMIT, growth


def _only_openers(k: int) -> str:
    return "- ```\n" * k


def _closed_fences(k: int) -> str:
    return "- ```\n  x\n  ```\n" * k


def _nested_in_one_fence(k: int) -> str:
    return "- ```\n" + "  - ```\n" * k


def _closed_fences_ending_in_cr(k: int) -> str:
    return _closed_fences(k).replace("\n", "\r")


def _closed_fences_ending_in_u2028(k: int) -> str:
    return _closed_fences(k).replace("\n", "\u2028")


@pytest.mark.parametrize("shape", [_only_openers, _closed_fences, _nested_in_one_fence, _closed_fences_ending_in_cr,
                                   _closed_fences_ending_in_u2028],
                         ids=["only_openers", "closed_fences", "nested_in_one_fence", "closed_fences_cr", "closed_fences_u2028"])
def test_list_items_that_open_a_fence_grow_linearly_in_the_text(shape) -> None:
    """Each item reads only the lines of its own fence (and the line of its marker), whatever ends the lines, and an item inside an open fence is not asked at all."""
    ratio, offered = growth(lambda k: partial(headings_as_queries, shape(k)), 500)
    assert offered == []
    assert ratio < GROWTH_LIMIT


@pytest.mark.parametrize(("body", "end"), [
    ("- ```\n  a\n  ```\nb\n", len("- ```\n  a\n  ```\n")),
    ("- ```\r\n  a\r\n  ```\r\nb", len("- ```\r\n  a\r\n  ```\r\n")),
    ("- ```\n  a\rb\n", len("- ```\n  a\r")),
    ("- ```\n  a\u2028b\n", len("- ```\n  a\u2028")),
    ("- ```\n  a\nb\n", len("- ```\n  a\n")),
    ("- ```\n  a", len("- ```\n  a")),
], ids=["lf", "crlf", "cr_breaks_line", "u2028_breaks_line", "unindented_ends_item", "no_final_newline"])
def test_the_fence_ends_after_its_closing_line_or_at_the_first_unindented_line(body: str, end: int) -> None:
    """Lines split as `str.splitlines` splits them, so the end is the same whichever separator the text uses."""
    item = next(s for s in segment(body) if s.kind == "list_item")
    assert list_fence_end(body, item) == end


def test_an_item_that_opens_its_own_fence_after_the_first_closed_still_hides_its_lines() -> None:
    """The skip covers the fence already open only: a later item's fence hides its own heading."""
    body = "- ```\n  a\n  ```\n\n- ```\n  ## Alpha beta\n  ```\n\n## Real one\n"
    assert headings_as_queries(body) == ["Real one"]
