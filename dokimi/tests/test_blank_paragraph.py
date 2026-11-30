# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``prose_lines`` blanks a paragraph of many lines in time linear in its lines, with the output the joined paragraph gave (#1261)."""

from __future__ import annotations

import random
from functools import partial

import pytest

from dokimi.memory import store
from dokimi.memory.store import _blank_blocks, _has_opener, prose_lines
from tests import test_blank_inline
from tests.growth_timing import GROWTH_LIMIT, growth


def _old_paragraph_above(lines: list[str], out: list[str], i: int) -> str:
    """The paragraph above line ``i`` as it was found and joined for every line."""
    k = i
    while k > 0 and lines[k - 1].strip() and not store._FENCE.match(lines[k - 1]):
        k -= 1
    return "\n".join(out[k:i])


def _ref_angle_link_end(line: str, pos: int, before: str = "") -> int | None:
    head = before + "\n" if before else ""
    text = head + line
    i = text.rfind("](", 0, len(head) + pos)
    if i < 0 or not _has_opener(text, i):
        return None
    m = store._ANGLE_LINK.match(text, i)
    return m.end() - len(head) if m and m.end() > len(head) + pos else None


def _ref_unpaired_run(line: str, before: str = ""):
    for m in store._BACKTICK_RUN.finditer(line):
        if not store._escaped(line, m.start()) and _ref_angle_link_end(line, m.start(), before) is None:
            return m
    return None


def _reference(lines: list[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``_blank_blocks`` with the paragraph above joined for every line and scanned as text, with no cache."""

    def blank_inline(line, closes_ahead, pos, above):
        before = above if isinstance(above, str) else _old_paragraph_above(lines, above.rows, len(above.rows))
        return test_blank_inline._rebuilding(line, closes_ahead, pos, before)

    with monkeypatch.context() as mp:
        mp.setattr(test_blank_inline, "_angle_link_end", _ref_angle_link_end)
        mp.setattr(test_blank_inline, "_unpaired_run", _ref_unpaired_run)
        mp.setattr(store, "_blank_inline", blank_inline)
        return _blank_blocks(lines)


COUNTEREXAMPLES = [
    "[x](<a\n`b`>) `c`",  # a destination that goes on at the next line
    "[x](<a\n`b`>) `c`\n`d` `e`\n[y](<`f`>) `g`",
    "[open\n" + "word `a` word\n" * 20 + "x](<`b`>) `c`",  # an opener many lines above
    "[open\n``` `a`\n](<`b`>) `c`",  # a fence ends the paragraph, even one that opens no block
    "[open\n```\nx\n```\n](<`b`>) `c`",
    "[open\n`x`\n](<`b`>) `c`",  # a line blanked to spaces does not end it
    "[open\n<!-- c -->\n](<`b`>) `c`",
    "[open\n\n](<`b`>) `c`",
    "".join(f"[x{k}](<`a`>) `b` ](<`c`>)\n" for k in range(12)),  # every line holds a ](
    "".join(f"x](<`a{k}`>) `b` [y\n" for k in range(12)),
    "[x](\n<`a`>) `b`\n[y](\n<`c`> \"t\n`d`\") `e`",
    "`a\nb` [x](<`c`>)\n`d",
    "[yyyy](\n\n[x](<`a`>) `b`",  # the ]( of the paragraph before is not the one above
    "z\n\n[x\ny](\n<`a`>) `b`",  # a ]( in the second row of a paragraph that is not the first
    "z\n\n[open\n`x`\n](<`b`>) `c`",
]


@pytest.mark.parametrize("text", COUNTEREXAMPLES)
def test_a_paragraph_blanks_as_the_joined_paragraph_above_did(text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert prose_lines(text) == _reference(text.split("\n"), monkeypatch)


def test_the_paragraph_above_is_the_lines_after_the_last_raw_blank_line_or_fence() -> None:
    assert prose_lines("[open\n``` `a`\n](<`b`>) `c`") == ["[open", "```    ", "](<   >)    "]  # no opener: the link is no link
    assert prose_lines("[open\n`x`\n](<`b`>) `c`") == ["[open", "   ", "](<`b`>)    "]  # the opener is in the paragraph


def test_a_link_destination_goes_on_at_the_next_line_as_it_did() -> None:
    assert prose_lines("[x](<a\n`b`>) `c`") == ["[x](<a", "   >)    "]
    assert store._blank_inline("`b`>) `c`", False, 0, "[x](<a") == ("   >)    ", "", None)


def test_the_blanked_lines_match_on_short_seeded_random_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(1261)
    pieces = ["`", "``", "`a`", "<!--", "-->", "[a](<", ">)", "](", "[", "]", " ", "\\", "x", "\n", "\n", "\n\n", "```\n", "~~~\n", "    ", "- ", "# "]
    for _ in range(2500):
        text = "".join(rng.choice(pieces) for _ in range(rng.randrange(1, 24)))
        assert prose_lines(text) == _reference(text.split("\n"), monkeypatch), text


def _ticks(k: int) -> str:
    return "word `a` word\n" * k


def _links(k: int) -> str:
    return "[x](<y>) word `a` word\n" * k


def _opener_at_the_top(k: int) -> str:
    return "[open\n" + _ticks(k)


@pytest.mark.parametrize("shape, first", [(_ticks, "word     word"), (_links, "[x](<y>) word     word"), (_opener_at_the_top, "[open")])
def test_a_paragraph_of_many_lines_grows_linearly_in_its_lines(shape, first: str) -> None:
    ratio, result = growth(lambda k: partial(prose_lines, shape(k)), 200)
    assert ratio < GROWTH_LIMIT
    assert result[0] == first
    assert len(result) == 16 * 200 + 1 + (shape is _opener_at_the_top)
