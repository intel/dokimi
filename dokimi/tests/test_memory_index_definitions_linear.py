# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``index_targets`` on an index of many reference definitions reads each line a bounded number of times (#1263).

The title scan reads each line of a title once instead of joining the lines per candidate end, and the
paragraph above a line is found by a start tracked down the text, not by a walk back per line. The work is
counted, not timed.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path

import pytest

from dokimi.memory import store
from dokimi.memory.store import MemoryEntry, MemoryStore, _definitions
from dokimi.memory.titles import title_spans
from tests.work_count import WORK_LIMIT, count_calls, count_pattern, work_ratio


def _targets(text: str) -> list[tuple[int, str, bool]]:
    return MemoryStore(Path("/x"), MemoryEntry("MEMORY.md", text, text, None), []).index_targets()


def _plain(n: int) -> str:
    return "".join(f"[l{i}]: f{i}.md\n" for i in range(n))


def _unclosed(n: int) -> str:
    return "".join(f"[l{i}]: f{i}.md 'a\n" for i in range(n))


REPROS = [pytest.param(_plain, id="no-title"), pytest.param(_unclosed, id="unclosed-title")]


def _old_title_spans(lines: list[str], begin: list[int], defs: dict) -> list[tuple[int, int]]:
    """The version that joined ``lines[k:end]`` for each candidate ``end`` and matched ``_TITLE_CLOSED`` on the join."""
    out = []
    for k, d in defs.items():
        joined = d.end() > len(lines[k])
        for end in range(k + 1 + joined, len(lines) + 1):
            head = "\n".join(lines[k:end])
            if store._TITLE_CLOSED.match(head[d.end(2):]):
                out.append((begin[k] + d.end(2), begin[k] + len(head)))
                break
            if end == len(lines) or not lines[end].strip():
                break
    return out


def _every_definition(lines: list[str]) -> dict:
    """The definitions the pattern matches, with no check that a title closes: the scan is also handed these."""
    out = {}
    for k, line in enumerate(lines):
        m = store._MD_REF_DEF.match(line) or (k + 1 < len(lines) and store._MD_REF_DEF.match(line + "\n" + lines[k + 1]))
        if m:
            out[k] = m
    return out


def _spans_both(text: str, every: bool = False) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    lines = text.split("\n")
    begin = [0]
    for line in lines:
        begin.append(begin[-1] + len(line) + 1)
    defs = _every_definition(lines) if every else _definitions(lines)
    return title_spans(lines, begin, defs), _old_title_spans(lines, begin, defs)


AWKWARD = [
    "[a]: f.md 'x'",
    '[a]: f.md "x"',
    "[a]: f.md (x)",
    "[a]: f.md 'x' y",
    "[a]: f.md 'x'   ",
    "[a]: f.md\t'x'",
    "[a]: f.md'x'",
    "[a]: f.md 'x\ny'",
    "[a]: f.md 'x\ny' z",
    "[a]: f.md 'x\ny\nz'",
    "[a]: f.md 'x\n\ny'",
    "[a]: f.md 'x\n   \ny'",
    "[a]: f.md (x\n(y)",
    "[a]: f.md (x(y)",
    "[a]: f.md (x\ny)",
    "[a]: f.md 'x\\'\ny'",
    "[a]: f.md 'x\\\ny'",
    "[a]: f.md 'x\\\\\ny'",
    "[a]: f.md 'x\\",
    "[a]: f.md \"x'\ny'\"",
    "[a]:\nf.md 'x'",
    "[a]:\nf.md 'x\ny'",
    "[a]:\nf.md 'x\ny' z",
    "[a]:\nf.md",
    "[a]: f.md 'x'\n[b]: g.md 'y'",
    "[a]: f.md 'x\n[b]: g.md 'y'",
    "[a]: f.md 'x\n[b]: g.md \"y\"\nz'",
    "[a]: f.md 'x\n[b]: g.md 'y",
    "[a]: f.md 'x\n\n[b]: g.md 'y'",
    "[a]: f.md\n'x'",
    "[a]: f.md '",
    "[a]: f.md 'x\n",
]


@pytest.mark.parametrize("every", [False, True], ids=["checked-definitions", "every-match"])
@pytest.mark.parametrize("text", AWKWARD)
def test_the_line_scan_gives_the_spans_of_the_join_scan_on_awkward_paragraphs(text: str, every: bool) -> None:
    new, old = _spans_both(text, every)
    assert new == old, text


def test_a_two_line_title_is_a_span_that_holds_the_links_on_both_lines() -> None:
    text = "[a]: f.md 'x [l](one.md)\ny [m](two.md)'\n[n](three.md)\n"
    assert _spans_both(text)[0] == [(9, 39)]
    assert [target for _, target, _ in _targets(text)] == ["f.md", "three.md"]


def test_a_title_that_cannot_close_is_no_span_and_its_links_stay() -> None:
    text = "[a]: f.md 'x [l](one.md)\ny' z\n"
    assert _spans_both(text)[0] == []
    assert "one.md" in [target for _, target, _ in _targets(text)]


def test_the_line_scan_gives_the_spans_of_the_join_scan_on_random_paragraphs() -> None:
    rng = random.Random(1263)
    pieces = ["[a]: f.md", "[b]:", "g.md", " ", " ", "'", "'", '"', "(", ")", "\\", "x", "y", "\n", "\n", "\n\n", "  ", "\t"]
    differing = []
    for _ in range(3000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 24)))
        for every in (False, True):
            new, old = _spans_both(text, every)
            if new != old:
                differing.append(text)
    assert not differing[:3]


@pytest.mark.parametrize("shape", REPROS)
def test_a_title_is_matched_on_its_own_lines_not_on_a_join_per_candidate_end(monkeypatch: pytest.MonkeyPatch, shape: Callable[[int], str]) -> None:
    tally = count_pattern(monkeypatch, store, "_TITLE_CLOSED")
    text = shape(960)
    _targets(text)
    assert tally.size <= len(text)  # the join scan reads the paragraph again for every candidate end of every definition


@pytest.mark.parametrize("shape", REPROS)
def test_the_paragraph_start_is_tracked_not_found_by_a_walk_back_per_line(monkeypatch: pytest.MonkeyPatch, shape: Callable[[int], str]) -> None:
    tally = count_pattern(monkeypatch, store, "_FENCE")
    assert work_ratio(tally, lambda n: _targets(shape(n)), 60) < WORK_LIMIT


@pytest.mark.parametrize("shape", REPROS)
def test_the_paragraph_above_is_not_read_for_a_line_with_no_code_span_or_comment(monkeypatch: pytest.MonkeyPatch, shape: Callable[[int], str]) -> None:
    # Test-narrowed: renamed, not removed: `_paragraph_above` is gone, so it counts the reads of the paragraph above.
    tally = count_calls(monkeypatch, store._Text, "tail", size=lambda *args, **kwargs: 1)
    _targets(shape(200))
    assert tally.calls == 0


def test_the_paragraph_above_is_not_read_for_a_backtick_left_over_when_no_link_is_above(monkeypatch: pytest.MonkeyPatch) -> None:
    # Test-narrowed: renamed, not removed: the paragraph above is not joined at all now, so no row of it is read.
    tally = count_calls(monkeypatch, store._Text, "tail", size=lambda *args, **kwargs: 1)
    _targets("[x]: a.md\n`a` `\n")  # the span is blanked, then the backtick left over is checked against the links above
    assert tally.calls == 0


def test_the_index_of_definitions_gives_its_targets() -> None:
    assert _targets(_plain(3)) == [(1, "f0.md", False), (2, "f1.md", False), (3, "f2.md", False)]
    assert _targets(_unclosed(2)) == [(1, "f0.md", False)]  # the last definition opens a title that never closes: no definition
