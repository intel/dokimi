# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``{a,b}`` brace of a manifest glob lists alternatives (``dokimi/docs/repo-evaluation-contract.md``, guidance globs)."""

from __future__ import annotations

import pytest

from dokimi.brace_alternatives import MAX_ALTERNATIVES, MAX_DEPTH
from dokimi.repos.manifest import match_glob


@pytest.mark.parametrize(("pattern", "path", "expected"), [
    ("src/{a,b}.h", "src/a.h", True),
    ("src/{a,b}.h", "src/b.h", True),
    ("src/{a,b}.h", "src/c.h", False),
    ("src/{a,b}.h", "src/{a,b}.h", False),
    ("**/{AGENTS,CLAUDE}.md", "AGENTS.md", True),
    ("**/{AGENTS,CLAUDE}.md", "x/CLAUDE.md", True),
    ("**/{AGENTS,CLAUDE}.md", "x/README.md", False),
    ("src/{a,b}/*.h", "src/a/x.h", True),
    ("src/{a,b}/*.h", "src/a/y/x.h", False),
    ("a{,b}", "a", True),
    ("a{,b}", "ab", True),
    ("a{,b}", "abb", False),
    ("{a,{b,c}}.md", "c.md", True),
    ("{a,{b,c}}.md", "d.md", False),
], ids=lambda v: str(v))
def test_a_comma_brace_lists_alternatives(pattern, path, expected):
    assert match_glob(pattern, path) is expected


@pytest.mark.parametrize(("pattern", "path", "expected"), [
    ("a{b}c", "a{b}c", True),
    ("a{b}c", "abc", False),
    ("{}", "{}", True),
    ("{}", "", False),
    ("a{b,c", "a{b,c", True),
    ("a{b,c", "ab", False),
    ("a,b}", "a,b}", True),
])
def test_a_brace_with_no_comma_or_no_partner_is_literal(pattern, path, expected):
    assert match_glob(pattern, path) is expected


def test_a_comma_brace_past_the_cap_reads_as_a_star_within_one_segment():
    pattern = "src/{" + ",".join(f"f{i}" for i in range(MAX_ALTERNATIVES + 1)) + "}.h"
    assert match_glob(pattern, "src/anything.h") is True
    assert match_glob(pattern, "src/a/b.h") is False
    assert match_glob(pattern, "src/anything.c") is False
    assert match_glob(pattern, "src/anything_h") is False  # the text after the brace is kept
    assert match_glob("x{a}/" + pattern, "x{a}/src/q.h") is True
    assert match_glob("x{a}/" + pattern, "xa/src/q.h") is False  # a brace with no comma stays literal past the cap too


def test_braces_nested_past_the_depth_cap_stay_literal_not_a_star():
    pattern = "{" * (MAX_DEPTH + 1) + "a,b" + "}" * (MAX_DEPTH + 1)
    assert match_glob(pattern, "unrelated.md") is False
    assert match_glob(pattern, "a") is False
    assert match_glob(pattern, pattern) is True
    ok = "{" * MAX_DEPTH + "a,b" + "}" * MAX_DEPTH  # a brace with no comma stays literal around each alternative
    assert match_glob(ok, "{" * (MAX_DEPTH - 1) + "a" + "}" * (MAX_DEPTH - 1)) is True
    assert match_glob(ok, "unrelated.md") is False


def test_braces_nested_past_the_depth_cap_stay_literal_also_past_the_alternative_cap():
    many = ",".join(f"f{i}" for i in range(MAX_ALTERNATIVES + 1))
    deep = "{" * (MAX_DEPTH + 1) + many + "}" * (MAX_DEPTH + 1)
    assert match_glob(deep, "unrelated.md") is False
    assert match_glob(deep, deep) is True
    first = "{" + many + "}" + deep  # an overflowing brace before the deep one
    assert match_glob(first, "unrelated.md") is False
    assert match_glob(first, first) is True


def test_a_brace_past_the_cap_next_to_a_brace_or_a_star_stays_within_one_segment():
    big = "{" + ",".join(f"f{i}" for i in range(MAX_ALTERNATIVES + 1)) + "}"
    assert match_glob(f"src/{big}{big}.h", "src/x.h") is True
    assert match_glob(f"src/{big}{big}.h", "src/deep/x.h") is False
    assert match_glob(f"src/*{big}.h", "src/deep/x.h") is False
    assert match_glob(f"src/{big}*.h", "src/deep/x.h") is False
    assert match_glob(f"src/*{big}.h", "src/xy.h") is True
    assert match_glob("src/{a,b,c,d,e}{f,g,h,i}.h", "src/deep/x.h") is False
