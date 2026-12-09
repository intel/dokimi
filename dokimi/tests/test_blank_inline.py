# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``_blank_inline`` blanks a line in one pass, and blanks what the version that rebuilt the line per span did (#1122)."""

from __future__ import annotations

import itertools
import random
import re
from functools import partial
from pathlib import Path

import pytest

from dokimi.code_spans import LINE_BREAK, CodeSpanScanner
from dokimi.memory import store
from dokimi.memory.store import MemoryEntry, MemoryStore, _angle_link_end, _blank_inline, _code_span, _unpaired_run, prose_lines
from tests.growth_timing import GROWTH_LIMIT, growth


def _rebuilding(line: str, closes_ahead: bool, pos: int = 0, before: str = "") -> tuple[str, str, re.Match | None]:
    """The function as it was: the line is rebuilt, and every later read sees the blanked text."""
    scan = CodeSpanScanner(line, pos, stop=LINE_BREAK)
    filled = line  # the same line with a blank as the filler, which the links are read on
    while True:
        code = _code_span(line, pos, scan)
        start = line.find("<!--", pos)
        if code is None and start < 0:
            return line, "", _unpaired_run(line, before, filled)
        if code is not None and (start < 0 or code.start() < start):
            if (link := _angle_link_end(filled, code.start(), before)) is not None:
                pos = link
                continue
            line = line[:code.start()] + " " * (code.end() - code.start()) + line[code.end():]
            filled = filled[:code.start()] + store._FILL * (code.end() - code.start()) + filled[code.end():]
            pos = code.end()
            continue
        end = line.find("-->", start + 2)
        if end >= 0:
            line = line[:start] + " " * (end + 3 - start) + line[end + 3:]
            filled = filled[:start] + store._FILL * (end + 3 - start) + filled[end + 3:]
            pos = end + 3
            continue
        block = start <= 3 and not line[:start].strip()
        if block or closes_ahead:
            return line[:start] + " " * (len(line) - start), "block" if block else "inline", None
        pos = start + 4


def _same(line: str, closes_ahead: bool, pos: int = 0, before: str = "") -> None:
    new = _blank_inline(line, closes_ahead, pos, before)
    old = _rebuilding(line, closes_ahead, pos, before)
    assert (new[0], new[1], new[2] and new[2].span()) == (old[0], old[1], old[2] and old[2].span()), (line, closes_ahead, pos, before)


SHAPES = [
    "`a` b `c`",
    "x `a` <!-- c --> `b` <!-- d -->",
    "<!-- c --> `a`",
    "`a`<!-- open",
    "<!-- open `a` still",
    "x <!-- open `a` still",
    "`<!-- not a comment` -->",
    "<!-- `not a span -->` x",
    "[t](<`a`>) `b` [u](<x>)",
    "[t](<`a` `b`>) `c` and `d",
    "[t](`a`) `b` ](<`c`>) [d](<`e`>)",
    "`](` [t](<`a`>) `b`",
    "[a `](` b](<`c`>)",
    "``a`` `b` ```c`` `d",
    "\\`a` `b` \\`c\\`",
    "`a` `",
    "a ` b `` c ``` d",
    "<!--> `a` <!---> `b`",
    "](<`a`>) `b`",
]


@pytest.mark.parametrize("line", SHAPES)
@pytest.mark.parametrize("closes_ahead", [False, True])
@pytest.mark.parametrize("before", ["", "[open", "[x](`a`) [y", "a ](<b> ["])
def test_the_blanked_line_is_the_one_the_rebuilding_scan_left(line: str, closes_ahead: bool, before: str) -> None:
    _same(line, closes_ahead, 0, before)
    _same(line, closes_ahead, 3, before)


@pytest.mark.timeout(150)  # 325,102 differential checks, ~2 s here: past the default 60 s on a runner 50x slower
def test_the_blanked_line_matches_on_every_short_text_and_seeded_random_ones() -> None:
    for chars in itertools.product("`<!->[]( \\a", repeat=5):
        text = "".join(chars)
        _same(text, False)
        _same(text, True, 1, "[")
    rng = random.Random(1122)
    for _ in range(3000):
        text = "".join(rng.choice(["`", "``", "<!--", "-->", "[a](<", ">)", "](", " ", "\\", "x"]) for _ in range(12))
        _same(text, rng.random() < 0.5, rng.choice([0, 0, 2]), rng.choice(["", "[", "[a](b) ["]))


def _ticks(n: int) -> str:
    return "`a` " * n


def _comments(n: int) -> str:
    return "<!-- c --> " * n


def _mixed(n: int) -> str:
    return "`a` <!-- c --> " * n


def _unclosed(n: int) -> str:
    return "x <!-- c " * n


def _blanked_openers(n: int) -> str:
    return "`](` " * n


@pytest.mark.parametrize("shape", [_ticks, _comments, _mixed, _blanked_openers])
def test_blanking_a_line_of_many_spans_and_comments_grows_linearly(shape) -> None:
    ratio, result = growth(lambda k: partial(_blank_inline, shape(k), False), 2000)
    assert ratio < GROWTH_LIMIT
    assert result[0].strip() == ""


def _link_then_spans(n: int) -> str:
    return "[x](<y>) " + _ticks(n)


def test_a_link_before_many_code_spans_grows_linearly() -> None:
    ratio, result = growth(lambda k: partial(_blank_inline, _link_then_spans(k), False), 2000)
    assert ratio < GROWTH_LIMIT
    assert result[0] == "[x](<y>) " + " " * 4 * 32000


@pytest.mark.parametrize("before", ["", "[open"])
def test_the_opener_of_a_link_is_looked_up_once_not_once_per_span(monkeypatch: pytest.MonkeyPatch, before: str) -> None:
    calls: list[int] = []
    real = store._has_opener

    def counting(text: str, close: int) -> bool:
        calls.append(close)
        return real(text, close)

    monkeypatch.setattr(store, "_has_opener", counting)
    _blank_inline(("x" if before else "[x") + "](<y>) " + _ticks(500) + "`b", False, 0, before)
    assert len(calls) == 2  # once while the spans are blanked, once for the unpaired run left at the end


def test_the_paragraph_above_is_not_copied_for_a_link_on_the_line(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[int] = []
    real = store._Text.tail

    def counting(self: store._Text, i: int) -> tuple[str, int]:
        text, shift = real(self, i)
        read.append(len(text) - len(self.line))  # what the text read holds beyond the line
        return text, shift

    monkeypatch.setattr(store._Text, "tail", counting)
    out, _, _ = _blank_inline("](<y>) " + _ticks(500) + "`b", False, 0, "[open " + "x" * 1000)
    assert out.startswith("](<y>) ")
    assert read and set(read) == {0}  # a link on the line is read from the line: no row above is joined to it


def test_the_backtick_runs_of_one_destination_are_checked_against_one_lookup_of_its_opener(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = store._has_opener

    def counting(text: str, close: int) -> bool:
        calls.append(close)
        return real(text, close)

    monkeypatch.setattr(store, "_has_opener", counting)
    line = "[x](<" + "` " * 500 + ">) `"
    run = _unpaired_run(line)
    assert run is not None and run.start() == len(line) - 1
    assert len(calls) == 1


def test_the_opener_of_a_link_in_the_rows_above_is_looked_up_without_reading_each_character(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[int] = []
    real = store._Text.__getitem__

    def counting(self: store._Text, i: int) -> str:
        read.append(i)
        return real(self, i)

    monkeypatch.setattr(store._Text, "__getitem__", counting)
    above = store._Above.of("\n".join("a](b" for _ in range(300)))
    assert not store._has_opener(store._Text(above, "x"), 1001)
    assert len(read) < 10  # each row is scanned whole: only the characters before the ``]`` itself are read


class _Sliced(str):
    """A string that counts the characters its slices return."""

    copied = 0

    def __getitem__(self, key):
        if isinstance(key, slice):
            self.copied += len(range(*key.indices(len(self))))
        return str.__getitem__(self, key)


def test_the_opener_of_each_link_of_one_row_is_found_without_reading_the_brackets_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real = store._escaped

    def counting_escaped(text: store._Chars, i: int) -> bool:
        nonlocal calls
        calls += 1
        return real(text, i)

    monkeypatch.setattr(store, "_escaped", counting_escaped)
    for k in (100, 1600):
        row = _Sliced("[x](a.md) " * k)
        text = store._Text(store._Above.of(""), row)
        closes = [i for i, c in enumerate(row) if c == "]"]
        calls = 0
        row.copied = 0
        assert all(store._has_opener(text, i) for i in closes)
        assert calls <= 2 * len(closes)  # at most one call for the close and one for the opener the backwards scan stops at
        assert row.copied == 0  # the row is read in place up to the close, never sliced into a prefix copy


def test_the_opener_of_each_link_of_a_row_above_is_found_without_copying_that_row() -> None:
    rows = [_Sliced("[x](a.md) " * 400) for _ in range(3)]
    above = store._Above.of("\n".join(rows))
    above.rows[:] = rows
    closes = [i for i, c in enumerate("\n".join(rows)) if c == "]"]
    text = store._Text(above, "")
    assert all(store._has_opener(text, i) for i in closes)
    assert sum(row.copied for row in rows) == 0  # #1520: no row above the line is sliced up to its close


@pytest.mark.parametrize("above, line, close, expected", [
    ("[a", "b]", 1, True),
    ("[a\nb", "c](x", 1, True),
    ("[a\n\nb", "c]", 1, False),
    ("[a\n", "b]", 1, False),
    ("\\[a", "b]", 1, False),
    ("[a]\nb", "c]", 1, False),
    ("[[a]\nb", "c]", 1, True),
    ("[a\nb\\", "]", 0, True),
])
def test_a_close_bracket_finds_its_opener_across_the_rows_above(above: str, line: str, close: int, expected: bool) -> None:
    text = store._Text(store._Above.of(above), line)
    joined = above + "\n" + line
    assert store._has_opener(text, len(above) + 1 + close) is expected
    assert store._has_opener(joined, len(above) + 1 + close) is expected


def test_the_text_of_the_rows_above_and_the_line_reads_as_the_joined_text() -> None:
    lines = ["o]ld", "", "a[b", "c]", "d]ef", "gh"]
    above = store._Above(lines[:5])
    for i in range(6):
        above.reach(lines, i)
    assert above.start == 2  # the raw blank line above ends the paragraph
    text = store._Text(above, lines[5])
    joined = "\n".join(lines[2:])
    assert [text[i] for i in range(len(joined))] == list(joined)
    for i in range(len(joined)):
        tail, shift = text.tail(i)
        assert shift == joined.rfind("\n", 0, i) + 1  # the offset of the row that holds ``i``
        assert tail == joined[shift:]
        assert store._has_opener(text, i) == store._has_opener(joined, i)
    assert [i for i in range(len(joined)) if store._has_opener(text, i)] == [2, 3, 4, 5]  # ``a[`` opens until the ``]`` after the row break closes it


def test_an_opener_blanked_inside_a_code_span_no_longer_opens_the_link() -> None:
    assert _blank_inline("`[`](<`a`>) `b`", False) == ("   ](<   >)    ", "", None)
    assert _blank_inline("[`[`](<`a`>) `b`", False) == ("[   ](<`a`>)    ", "", None)
    _same("`[`](<`a`>) `b`", False)
    _same("[`[`](<`a`>) `b`", False)


@pytest.mark.parametrize("before, kept", [("[x](", "<`a`>) "), ("x](", "<   >) ")])
def test_a_link_opened_on_the_line_above_holds_the_spans_of_its_destination(before: str, kept: str) -> None:
    out, _, run = _blank_inline("<`a`>) `b` `c`", False, 0, before)
    assert out == kept + " " * (len(out) - len(kept))
    assert run is None
    _same("<`a`>) `b` `c`", False, 0, before)


@pytest.mark.parametrize("line, out", [("[x](`a`<`a`>)", "[x](   <   >)"), ("[x](`a` <`a`>) `b`", "[x](    <   >)    "),
                                       ("[x](<`<` `a`>)", "[x](<    `a`>)")])
def test_a_link_that_matches_only_once_a_code_span_is_blanked_still_holds_its_spans(line: str, out: str) -> None:
    assert _blank_inline(line, False)[0] == out  # a ``](`` that does not match yet stays live while a ``<`` may follow it
    _same(line, False)


@pytest.mark.parametrize("line, out", [
    ("[x]( `a` <y `b`>)", "[x](     <y    >)"),  # `a` is the destination and ``<y`` no title: no link, so ``b`` is a span
    ("[x]( <y `b`>)", "[x]( <y `b`>)"),
    ("[x]( `a` <y b>)", "[x](     <y b>)"),
    ("[x](<a `b`>)", "[x](<a `b`>)"),
    ("[x](<a `b`> \"t `c`\")", "[x](<a `b`> \"t `c`\")"),
    ("[`c`](<a `b`>)", "[   ](<a `b`>)"),
])
def test_a_code_span_before_an_angle_destination_is_not_whitespace(line: str, out: str) -> None:
    assert _blank_inline(line, False)[0] == out
    _same(line, False)


@pytest.mark.parametrize("text, lines", [
    ("[x]( `a`\n<y `b`>)", ["[x](    ", "<y    >)"]),  # a span on the line above is not whitespace either
    ("[x]( `a` <y ` z>)\nfoo` bar", ["[x](     <y      ", "     bar"]),  # no link: the lone backtick opens a span that closes on line 2
    ("[x](\n<y `b`>)", ["[x](", "<y `b`>)"]),
    ("[x](<a\n`b`>) `c`", ["[x](<a", "   >)    "]),
    ("~~~\nx\n~~~\n[x](\n<y `b`>)", ["   ", " ", "   ", "[x](", "<y `b`>)"]),  # a fence above: the paragraph above starts after it
])
def test_a_code_span_on_the_line_above_an_angle_destination_is_not_whitespace(text: str, lines: list[str]) -> None:
    assert prose_lines(text) == lines


@pytest.mark.parametrize("text, targets", [
    ("[x]( `a` <y `b`>)", []),  # the first example of #1343: a span is text before ``<y``, so no destination
    ("[x]( `a`\n<y `b`>)", []),
    ("[x]( `a` <y b>)", []),
    ("[x](a`b`c)", [(1, "a`b`c", True)]),  # a span inside a bare destination is part of it, read from the raw text
    ("[x]( <y `b`>)", [(1, "y `b`", True)]),
    ("[x](<a `b`>) `c`", [(1, "a `b`", True)]),
    ("[x](foo`(bar`)", []),  # the parenthesis of the span is a parenthesis of the destination, which is never closed
    ("[x](`(`a)", []),
    ("[x](a`(b`)c)", [(1, "a`(b`)c", True)]),  # balanced in the raw text: the destination runs past the span
    ("~~~\nx\n~~~\n[x](\n<y `b`>)", [(4, "y `b`", True)]),  # a link after a block blanked whole is still checked
    ("<!--\nc\n-->\n[x](\n<y `b`>)", [(4, "y `b`", True)]),
])
def test_index_targets_reject_a_link_whose_destination_follows_a_code_span(text: str, targets: list[tuple[int, str, bool]]) -> None:
    index = MemoryEntry("MEMORY.md", text, text, None)
    assert MemoryStore(Path("/x"), index, []).index_targets() == targets


@pytest.mark.parametrize("text, targets", [
    ("[x]( `a` <y b>)\n\n[x]: missing.md", [(3, "missing.md", True)]),  # no inline link, so [x] uses the definition
    ("[x](a`b`c)\n\n[x]: missing.md", [(1, "a`b`c", True), (3, "missing.md", False)]),  # an inline link: no use
    ("[x](foo`(bar`)\n\n[x]: missing.md", [(3, "missing.md", True)]),  # never closed in the raw text: a use
    ("[x](a`(`b)[y](z))", [(1, "a`(`b)[y](z)", True)]),  # [y](z) is inside the destination, no link of its own
])
def test_a_label_and_a_link_are_read_as_index_targets_reads_a_destination(text: str, targets: list[tuple[int, str, bool]]) -> None:
    index = MemoryEntry("MEMORY.md", text, text, None)
    assert MemoryStore(Path("/x"), index, []).index_targets() == targets


def test_the_filled_lines_keep_every_line_of_the_text_and_its_columns() -> None:
    lines = ["[x]( `a` <y `b`>)", "```", "code", "```"]
    blanked, filled = store._blank_blocks(lines)
    assert len(filled) == len(lines)
    assert filled == ["[x]( \x00\x00\x00 <y \x00\x00\x00>)", "   ", "    ", "   "]
    assert [len(f) for f in filled] == [len(b) for b in blanked]


def test_scanning_past_many_comment_openers_with_no_close_grows_linearly() -> None:
    ratio, result = growth(lambda k: partial(_blank_inline, _unclosed(k), False), 2000)
    assert ratio < GROWTH_LIMIT
    assert result[0] == _unclosed(32000)


def _index(text: str) -> store.MemoryStore:
    return store.MemoryStore(Path("."), store.MemoryEntry("MEMORY.md", text, text, None), [])


def _shapes() -> list[str]:
    fixed = ["[a](b)", "a](b)", "[[a]](b)", "\\[a](b)", "[a\\](b)", "[a\n](b)", "[a\n\n](b)", "\n[a](b)", "[a](b) [c](d)\n\n[e](f) ](g)",
             "[a](b) ](c) [d](e)", "]](x) [[[y]](z)", "\\\\[a](b)", "\\\\\\[a](b)", "[a]\n\n[b](c)"]
    rng = random.Random(1262)
    return fixed + ["".join(rng.choice("[]()\\\na") for _ in range(rng.randint(1, 40))) for _ in range(400)]


def test_the_closes_found_in_one_pass_are_those_the_backward_scan_finds() -> None:
    """``index_targets`` must give the same links as before: each ``]`` it asks about is answered as ``_has_opener`` does."""
    for text in _shapes():
        closes = {m.start() for m in re.finditer(r"\]", text)}
        assert store._closing_openers(text, closes) == {i for i in closes if store._has_opener(text, i)}, text


@pytest.mark.parametrize(("text", "found"), [
    ("[a](b)", ["b"]), ("a](b)", []), ("[[a]](b)", ["b"]), ("\\[a](b)", []), ("[a\\](b)", []), ("[a\n](b)", ["b"]),
    ("[a\n\n](b)", []), ("\n[a](b)", ["b"]), ("[a](b) ](c) [d](e)", ["b", "e"]),
    ('[a](b)\n\n[d]: x "see [e](f)"\n', ["b", "x"]),
])
def test_the_index_links_are_as_before(text: str, found: list[str]) -> None:
    assert [t for _, t, _ in _index(text).index_targets()] == found


def test_title_spans_are_sorted_and_the_overlapping_ones_joined() -> None:
    assert store._merged([(5, 9), (1, 3), (2, 6), (20, 21)]) == ([1, 20], [9, 21])
    assert store._merged([(4, 5), (1, 2)]) == ([1, 4], [2, 5])


def test_index_targets_asks_no_opener_per_link(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []

    def has_opener(*args) -> bool:
        calls.append(args)
        return True

    monkeypatch.setattr(store, "_has_opener", has_opener)
    assert len(_index("[a](b) " * 50).index_targets()) == 50
    assert calls == []


def _spaced(n: int) -> str:
    return "[ " + "a](b) " * n  # one opener, then links with none: each scan back ran to the paragraph's start


def _lined(n: int) -> str:
    return "[\n" + "a](b)\n" * n


def _slashed(n: int) -> str:
    return "\\[a](b) " * n


@pytest.mark.parametrize(("text", "used"), [
    ("[a](<b [c]>)", []), ('[a](b "see [c]") [d]', ["d"]), ("[a](b) [c](d) [e]", ["e"]), ("[a](b)[c]", ["c"]),
    ("[x] [a](b [c]) [y]", ["a", "c", "x", "y"]), ("[a](b) x [c] [d](e)", ["c"]),
])
def test_a_label_inside_a_link_destination_or_title_is_no_use(text: str, used: list[str]) -> None:
    lines = text.split("\n")
    assert sorted(store._used_labels(lines, lines, store._definitions(lines))) == used


def test_index_targets_of_many_links_on_one_line_grows_linearly() -> None:
    ratio, result = growth(lambda k: _index("[a](b) " * k).index_targets, 500)
    assert ratio < GROWTH_LIMIT
    assert len(result) == 8000


@pytest.mark.parametrize("shape", [_spaced, _lined, _slashed])
def test_finding_the_openers_of_many_links_grows_linearly(shape) -> None:
    def timed(k: int):
        text = shape(k)
        closes = {m.start() for m in re.finditer(r"\]\(", text)}
        return partial(store._closing_openers, text, closes)

    ratio, result = growth(timed, 2000)
    assert ratio < GROWTH_LIMIT
    assert len(result) == (0 if shape is _slashed else 1)
