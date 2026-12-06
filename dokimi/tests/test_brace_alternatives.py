# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The alternatives of a ``{a,b}`` brace and the caps on them (``dokimi/docs/repo-evaluation-contract.md``, guidance globs)."""

from __future__ import annotations

from dokimi import brace_alternatives
from dokimi.brace_alternatives import expand, over_cap, too_deep


def _brace(n: int) -> str:
    return "{" + ",".join(f"f{i}" for i in range(n)) + "}"


def test_the_alternative_cap_is_sixteen_in_total():
    assert expand(_brace(16)) == [f"f{i}" for i in range(16)]
    assert expand(_brace(17)) is None
    assert over_cap(_brace(16)) is False
    assert over_cap(_brace(17)) is True


def test_the_cap_counts_the_product_of_the_braces():
    assert len(expand("{a,b,c,d}{e,f,g,h}") or []) == 16
    assert expand("{a,b,c,d,e}{f,g,h,i}") is None
    assert over_cap("{a,b,c,d,e}{f,g,h,i}") is True


def test_a_brace_with_no_comma_alone_is_not_expanded():
    assert expand("a{b}c") is None
    assert expand("{}") is None
    assert expand("{a,b}{c}") == ["a{c}", "b{c}"]  # one comma brace is enough, the other stays literal
    assert expand("{c}{a,b}") == ["{c}a", "{c}b"]


def test_a_brace_right_after_a_literal_character_is_read():
    assert expand("a{b,c}") == ["ab", "ac"]
    assert expand("ab{c,d}e{f,g}") == ["abcef", "abceg", "abdef", "abdeg"]


def test_a_comma_closing_a_nested_brace_is_not_a_top_level_cut():
    assert expand("{a,{b,}}") == ["a", "b", ""]


def test_nesting_is_read_up_to_thirty_two_braces():
    assert expand("{" * 32 + "a,b" + "}" * 32) is not None
    assert expand("{" * 33 + "a,b" + "}" * 33) is None
    assert too_deep("{" * 32 + "a,b" + "}" * 32) is False
    assert too_deep("{" * 33 + "a,b" + "}" * 33) is True
    assert too_deep("a{b}c") is False


def test_an_overflowing_brace_is_refused_before_its_options_are_read(monkeypatch):
    calls = []
    real = brace_alternatives._sequence

    def counting(*args, **kwargs):
        calls.append(args[2:4])
        return real(*args, **kwargs)

    monkeypatch.setattr(brace_alternatives, "_sequence", counting)
    assert expand(_brace(1000)) is None
    assert len(calls) == 1
