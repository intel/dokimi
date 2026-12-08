# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A code span ``NPY_INT32/64`` names two identifiers, not a path (docs/repo-evaluation-contract.md, a path in a code span)."""

from __future__ import annotations

from functools import partial

import pytest

from dokimi.repos.l0 import braces
from dokimi.repos.l0.identifier_claims import check_suffix_pair
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree
from tests.growth_timing import GROWTH_LIMIT, growth


def _claims(tmp_path, span: str, files: dict[str, str], dirs: tuple[str, ...] = ()):
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    for d in dirs:
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    scan = Scan(WorkTree(tmp_path), frozenset())
    scan.check_span("AGENTS.md", 7, span, f"- `{span}`")
    return [(c.kind, c.claim, c.status, c.line) for c in scan.claims]


SRC = {"src/fill.c": "int fill(int t) { return t == NPY_INT64; }\n", "AGENTS.md": "x\n"}


def test_a_pair_is_two_identifiers_each_judged_alone(tmp_path):
    assert _claims(tmp_path, "NPY_INT32/64", SRC) == [
        ("identifier", "NPY_INT32", "unresolved", 7),
        ("identifier", "NPY_INT64", "ok", 7),
    ]


@pytest.mark.parametrize("span", ["viRngUniformBits32/64", "viRngUniformBits32"])
def test_a_pair_of_names_that_are_no_identifiers_makes_no_claim(tmp_path, span):
    assert _claims(tmp_path, span, SRC) == []


def test_a_directory_before_the_slash_keeps_the_path_verdict(tmp_path):
    assert _claims(tmp_path, "lib32/64", {"lib32/a.c": "x\n"}) == [("path", "lib32/64", "fail", 7)]


@pytest.mark.parametrize("span", ["src/a32", "x86_64/foo", "a32/64/b", "32/64", "./NPY_INT32/64", "NPY_INT32/64/"])
def test_other_shapes_stay_paths(tmp_path, span):
    assert {(kind, claim) for kind, claim, *_ in _claims(tmp_path, span, SRC)} == {("path", span)}


@pytest.mark.parametrize("word", ["CamelCase", "camelCase", "PascalCase", "snake_case", "kebab_case",
                                  "SCREAMING_SNAKE_CASE", "UPPER_CASE", "UPPER_SNAKE_CASE", "lower_case"])
def test_a_naming_convention_word_is_no_identifier_claim(tmp_path, word):
    assert _claims(tmp_path, word, SRC) == []


def test_a_directory_is_looked_for_where_a_shell_fence_has_cd_ed(tmp_path):
    (tmp_path / "sub" / "NPY_INT32").mkdir(parents=True)
    (tmp_path / "sub" / "NPY_INT32" / "a.c").write_text("x\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("x\n", encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    scan._cd = ["sub"]
    scan.check_span("AGENTS.md", 3, "NPY_INT32/64", "- `NPY_INT32/64`")
    assert [(c.kind, c.claim) for c in scan.claims] == [("path", "NPY_INT32/64")]


def test_a_span_that_is_no_pair_is_refused_with_false(tmp_path):
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert check_suffix_pair(scan, lambda p: False, [""], "AGENTS.md", 1, "src/a32", "") is False
    assert check_suffix_pair(scan, lambda p: True, [""], "AGENTS.md", 1, "NPY_INT32/64", "") is False
    assert scan.claims == []


def test_a_long_digit_run_is_rejected_in_linear_time():
    ratio, pair = growth(lambda k: partial(braces.suffix_pair, "NPY_INT" + "3" * k + "/foo"), 500)
    assert ratio < GROWTH_LIMIT
    assert pair is None


def test_the_shape_of_a_pair():
    assert braces.suffix_pair("NPY_INT32/64") == ("NPY_INT32", "NPY_INT64")
    assert braces.suffix_pair("a1b32/64") == ("a1b32", "a1b64")
    assert [braces.suffix_pair(s) for s in ("src/a32", "x86_64/foo", "32/64", "a32/b", "a32/64/")] == [None] * 5
