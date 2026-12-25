# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A path or glob found only below a directory the text does not name (``ok_suffix``) names the match nearest the claim
(docs/repo-evaluation-contract.md, section 8, "A glob is tried the same way"; #2218)."""

from __future__ import annotations

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree

KERNELS = {"a/x/src/k.hpp": "x\n", "b/y/src/k.hpp": "x\n"}
BELOW = "below a directory the text does not name; "


def _claims(root, files: dict[str, str], guidance: str = "AGENTS.md") -> dict[str, tuple[str, str, str]]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(root), frozenset())
    scan.check_file(guidance)
    return {c.claim: (c.status, c.why, c.match) for c in scan.claims}


def test_a_path_and_a_glob_below_an_unnamed_directory_name_the_match_nearest_the_guidance_file(tmp_path):
    got = _claims(tmp_path, {"b/AGENTS.md": "- Kernel in `src/k.hpp` and `src/k*.hpp`.\n", **KERNELS}, "b/AGENTS.md")
    assert got["src/k.hpp"] == ("ok_suffix", BELOW + "2 match(es), e.g. b/y/src/k.hpp", "b/y/src/k.hpp")
    assert got["src/k*.hpp"] == ("ok_suffix", BELOW + "2 match(es), e.g. b/y/src/k.hpp", "")


def test_a_directory_the_list_item_names_comes_before_the_guidance_files_own(tmp_path):
    text = "- `c/` holds `src/k.hpp` and `src/k*.hpp`.\n"
    got = _claims(tmp_path, {"b/AGENTS.md": text, **KERNELS, "c/z/src/k.hpp": "x\n"}, "b/AGENTS.md")
    assert got["src/k.hpp"][2] == "c/z/src/k.hpp"
    assert got["src/k*.hpp"][1] == BELOW + "3 match(es), e.g. c/z/src/k.hpp"


def test_a_match_inside_a_submodule_comes_last(tmp_path):
    modules = '[submodule "m"]\n\tpath = b/y\n\turl = https://example.invalid/m.git\n'
    got = _claims(tmp_path, {".gitmodules": modules, "b/AGENTS.md": "See `src/k.hpp` and `src/k*.hpp`.\n", **KERNELS}, "b/AGENTS.md")
    assert got["src/k.hpp"][2] == "a/x/src/k.hpp"
    assert got["src/k*.hpp"][1] == BELOW + "2 match(es), e.g. a/x/src/k.hpp"


def test_equally_near_matches_keep_path_order(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": "See `src/k.hpp` and `src/k*.hpp`.\n", **KERNELS})
    assert got["src/k.hpp"][2] == "a/x/src/k.hpp"
    assert got["src/k*.hpp"][1] == BELOW + "2 match(es), e.g. a/x/src/k.hpp"


@pytest.mark.parametrize("claim", ["src/kern/", "src/k*/"])
def test_a_trailing_slash_names_the_nearest_directory_not_a_nearer_file(tmp_path, claim):
    files = {"b/c/AGENTS.md": f"See `{claim}`.\n", "a/src/kern/x": "x\n", "b/y/src/kern/x": "x\n", "b/c/z/src/kern": "x\n"}
    status, why, _ = _claims(tmp_path, files, "b/c/AGENTS.md")[claim]
    assert (status, why.rpartition("e.g. ")[2]) == ("ok_suffix", "b/y/src/kern")
