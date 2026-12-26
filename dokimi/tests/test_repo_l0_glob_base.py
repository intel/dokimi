# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A glob is read in the guidance file's directory as that directory is written: a wildcard in its name matches no other directory
(docs/repo-evaluation-contract.md, section 8, "The directory a glob is read in is taken as written"; #2239)."""

from __future__ import annotations

import sys

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a directory named pkg? cannot be created on Windows")


def _claims(root, files: dict[str, str], guidance: str) -> dict[str, tuple[str, str]]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(root), frozenset({"pytest"}))
    scan.check_file(guidance)
    return {c.claim: (c.status, c.why) for c in scan.claims}


SUB = {"src/pkg?/AGENTS.md": "- `sub/gen_*.cfg`\n", "src/pkg?/sub/keep.txt": "x\n", "src/pkga/sub/gen_a.cfg": "x\n"}


def test_a_wildcard_in_the_guidance_directory_does_not_reach_a_sibling_directory(tmp_path):
    got = _claims(tmp_path, SUB, "src/pkg?/AGENTS.md")
    assert got["sub/gen_*.cfg"] == ("fail", "src/pkg?/sub/ exists but nothing in it matches gen_*.cfg")


def test_a_glob_still_matches_in_a_guidance_directory_with_a_wildcard_in_its_name(tmp_path):
    got = _claims(tmp_path, {**SUB, "src/pkg?/sub/gen_b.cfg": "x\n"}, "src/pkg?/AGENTS.md")
    assert got["sub/gen_*.cfg"] == ("ok", "glob src/pkg?/sub/gen_*.cfg -> e.g. src/pkg?/sub/gen_b.cfg")


@pytest.mark.parametrize(("guidance", "claim", "files", "want"), [
    ("lib?/pkg/AGENTS.md", "../inc/gen_*.h", ["liba/inc/gen_a.h", "lib?/inc/keep.txt"], ("fail", "lib?/inc/ exists but nothing in it matches gen_*.h")),
    ("lib/pkg?/AGENTS.md", "../inc/gen_*.h", ["lib/inc/gen_a.h"], ("ok", "glob lib/inc/gen_*.h -> e.g. lib/inc/gen_a.h")),
    ("pkg?/AGENTS.md", "../gen_*.h", ["gen_a.h"], ("ok", "glob gen_*.h -> e.g. gen_a.h")),
], ids=["not-a-sibling", "one-level-up", "the-root"])
def test_a_leading_dot_dot_comes_off_the_guidance_directory(tmp_path, guidance, claim, files, want):
    assert _claims(tmp_path, {guidance: f"- `{claim}`\n", **dict.fromkeys(files, "x\n")}, guidance)[claim] == want


def test_a_directory_a_cd_reaches_below_a_wildcard_name_is_literal_too(tmp_path):
    files = {"src/pkg?/AGENTS.md": "```bash\ncd sub\npytest tests/test_*.py\n```\n", "src/pkg?/sub/tests/conf.txt": "x\n", "src/pkga/sub/tests/test_a.py": "x\n"}
    got = _claims(tmp_path, files, "src/pkg?/AGENTS.md")
    assert got["tests/test_*.py"] == ("fail", "src/pkg?/sub/tests/ exists but nothing in it matches test_*.py")


@pytest.mark.parametrize(("text", "claim", "want"), [
    ("- `sub/gen_*.cfg`\n", "sub/gen_*.cfg", ("fail", "src/pkg?/sub/ exists but nothing in it matches gen_*.cfg")),
    ("- `sub/`\n  - `gen_*.cfg`\n", "gen_*.cfg", ("fail", "src/pkg?/sub/ exists but nothing in it matches gen_*.cfg; a bare glob in a list item under one that names src/pkg?/sub/ is read there")),
    ("- `out/gen_*.cfg`\n", "out/gen_*.cfg", ("unresolved", "glob out/gen_*.cfg matches nothing in the tree; a build may create it")),
], ids=["in-its-parent", "under-a-directory-item", "nowhere"])
def test_a_gitignore_of_a_sibling_directory_says_nothing_about_the_glob(tmp_path, text, claim, want):
    # `?` filled in as `x` names `src/pkgx/`, whose rules ignore the files a build puts there, not in `src/pkg?/`
    files = {"src/pkg?/AGENTS.md": text, "src/pkg?/sub/keep.txt": "x\n", "src/pkgx/.gitignore": "*.cfg\n", "src/pkgx/sub/keep.txt": "x\n", "src/pkgx/out/keep.txt": "x\n"}
    assert _claims(tmp_path, files, "src/pkg?/AGENTS.md")[claim] == want


def test_a_gitignore_of_the_guidance_directory_itself_still_explains_the_miss(tmp_path):
    files = {"src/pkg?/AGENTS.md": "- `out/gen_*.cfg`\n", "src/pkg?/.gitignore": "out/\n"}
    status, why = _claims(tmp_path, files, "src/pkg?/AGENTS.md")["out/gen_*.cfg"]
    assert status == "unresolved" and why.endswith("; src/pkg?/.gitignore:1 (`out/`) ignores it, so it is likely generated rather than tracked")


def test_a_pytest_node_is_not_read_in_a_sibling_directory(tmp_path):
    files = {"src/pkg?/AGENTS.md": "```bash\npytest tests/test_*.py::test_x\n```\n", "src/pkg?/tests/test_a.py": "def test_y(): ...\n",
             "src/pkga/tests/test_b.py": "def test_x(): ...\n"}
    got = _claims(tmp_path, files, "src/pkg?/AGENTS.md")
    assert got["tests/test_*.py::test_x"] == ("fail", "not defined in src/pkg?/tests/test_a.py")
