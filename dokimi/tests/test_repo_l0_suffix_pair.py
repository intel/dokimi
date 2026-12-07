# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A code span ``NPY_INT32/64`` names two identifiers, not a path (docs/repo-evaluation-contract.md, a path in a code span)."""

from __future__ import annotations

import pytest

from dokimi.repos.l0 import braces
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree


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


def test_the_shape_of_a_pair():
    assert braces.suffix_pair("NPY_INT32/64") == ("NPY_INT32", "NPY_INT64")
    assert braces.suffix_pair("a1b32/64") == ("a1b32", "a1b64")
    assert [braces.suffix_pair(s) for s in ("src/a32", "x86_64/foo", "32/64", "a32/b", "a32/64/")] == [None] * 5
