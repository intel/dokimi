# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo scan`` reads a ``{a,b}`` brace of a code span as alternatives and judges each on its own (#1482)."""

from __future__ import annotations

import pytest

from tests.test_repo_l0_cases import _by_file, _scan, _verdicts

_LINES = ("### Layout\n\n- `gone.h` is a header.\n- `gone.{h,cpp}` is a header and its source.\n"
          "- `{lib,include}/gone.h` is a header.\n- `src/gone.h` is a header.\n"
          "- `src/gone.{h,cpp}` is a header and its source.\n- `src/a.{h,cpp}` is a header and its source.\n")


@pytest.mark.parametrize("files, a_cpp", [
    ({"src/a.h": "", "src/a.cpp": ""}, "ok"),
    ({"src/a.h": ""}, "fail"),
], ids=["both files", "src/a.cpp gone"])
def test_a_brace_with_a_comma_is_a_claim_whose_alternatives_are_each_judged(tmp_path, files, a_cpp):
    got = _verdicts(_scan(tmp_path, _LINES, files))
    assert {claim: status for (_, claim), status in got.items()} == {
        "gone.h": "unresolved", "gone.{h,cpp}": "unresolved", "{lib,include}/gone.h": "unresolved",
        "src/gone.h": "fail", "src/gone.{h,cpp}": "fail", "src/a.{h,cpp}": a_cpp}


def test_a_failed_alternative_is_named_and_outranks_an_unresolved_one(tmp_path):
    got = _by_file(_scan(tmp_path, "`src/a.{h,cpp}` `{lib,src}/a.h` `{lib,src}/a.{h,c}`\n", {"src/a.h": ""}))
    assert got[("AGENTS.md", "src/a.{h,cpp}")] == ("fail", "src/a.cpp: src/ exists but src/a.cpp does not")
    assert got[("AGENTS.md", "{lib,src}/a.h")][0] == "unresolved"  # src/a.h is there, lib/a.h is not
    assert got[("AGENTS.md", "{lib,src}/a.{h,c}")] == ("fail", "src/a.c: src/ exists but src/a.c does not")


def test_a_nested_brace_is_expanded_and_one_past_the_cap_is_a_glob(tmp_path):
    many = "src/{" + ",".join(f"f{i}" for i in range(17)) + "}.h"
    agents = f"`src/{{a.{{h,c}},b.h}}` `src/{{a,b}}.{{h,c}}` `{many}` `{{a,b}}.h`\n"
    got = _verdicts(_scan(tmp_path, agents, {"src/a.h": "", "src/a.c": "", "src/b.h": ""}))
    assert got[("path", "{a,b}.h")] == "ok_basename"  # a comma brace in the stem of a bare name
    assert got[("path", "src/{a.{h,c},b.h}")] == "ok"
    assert got[("path", "src/{a,b}.{h,c}")] == "fail"  # src/b.c is gone
    assert got[("path", many)] == "ok"  # past 16 alternatives: each brace reads as `*`


def test_a_brace_without_a_comma_stays_a_template_and_a_comma_outside_a_brace_is_no_path(tmp_path):
    got = _verdicts(_scan(tmp_path, "`{run}/x.json` `a,b/c` `{a,b/c` `x,y.h` `x.{h,foo}`\n", {"out/x.json": ""}))
    assert got == {("path", "{run}/x.json"): "ok"}
