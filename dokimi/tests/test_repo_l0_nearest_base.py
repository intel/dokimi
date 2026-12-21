# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1879: a relative path in a nested guidance file is tried at the file's directory, each directory above it, then the root.

Contract §8: a path claim is tried at the guidance file's directory, then each directory above it, then the root.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from dokimi.repos.l0 import node_files
from dokimi.repos.l0.core import Scan, ancestors, glob_regex
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: nearest-base
source: {url: https://github.com/example/nearest-base}
guidance:
  globs: ["**/AGENTS.md"]
"""
SUB_AGENTS = "# AGENTS.md - sub/\n\n- `README.md` - what this directory holds\n- [README](README.md) - a link, read in this directory only\n"


def _repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"), *flags])
    args.func(args)
    return capsys.readouterr().out


def _claims(root: Path, capsys) -> dict[tuple[str, str], tuple[str, str]]:
    data = json.loads(_scan(root, capsys, "--json"))["data"]
    return {(c["file"], c["claim"]): (c["status"], c["why"]) for c in data["claims"] if c["kind"] != "link"}


def _both_readmes(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {"README.md": "# Project\n", "sub/README.md": "# sub\n", "AGENTS.md": "The module is in `sub/`.\n",
            "sub/AGENTS.md": SUB_AGENTS, **(extra or {})}


def test_a_name_both_directories_hold_resolves_to_the_nested_file_and_the_list_names_it(tmp_path, capsys):
    root = _repo(tmp_path, _both_readmes({"sub/README.md": "# sub\n\n- `AGENTS.md`\n"}))  # a doc with no claim is not in the line (#1753)
    assert _claims(root, capsys)[("sub/AGENTS.md", "README.md")] == ("ok", "sub/README.md")
    out = _scan(root, capsys)
    assert "named by the guidance, not scanned: sub/README.md (sub/AGENTS.md:3, sub/AGENTS.md:4)" in out
    data = json.loads(_scan(root, capsys, "--json"))["data"]
    assert data["referenced_unscanned"] == [{"file": "sub/README.md", "named_by": ["sub/AGENTS.md:3", "sub/AGENTS.md:4"],
                                             "counts": {"ok": 1, "unresolved": 0, "fail": 0, "total": 1}}]


def test_a_name_only_the_root_holds_still_resolves_to_the_root_file(tmp_path, capsys):
    files = _both_readmes()
    del files["sub/README.md"]
    root = _repo(tmp_path, files)
    assert _claims(root, capsys)[("sub/AGENTS.md", "README.md")] == ("ok", "README.md")


@pytest.mark.parametrize(("file", "bases"), [
    ("a/b/AGENTS.md", ["a/b", "a", ""]),
    ("benchmarks/AGENTS.md", ["benchmarks", ""]),
    ("AGENTS.md", [""]),
])
def test_ancestors_lists_the_nearest_directory_first_and_the_root_last(file, bases):
    assert ancestors(file) == bases


def test_a_glob_both_directories_match_names_the_nested_match(tmp_path, capsys):
    agents = "# sub\n\n- `docs/*.md` - the pages\n"
    root = _repo(tmp_path, {"docs/a.md": "", "sub/docs/b.md": "", "sub/AGENTS.md": agents, "AGENTS.md": "x\n"})
    status, why = _claims(root, capsys)[("sub/AGENTS.md", "docs/*.md")]
    assert (status, why.split(" -> ")[0]) == ("ok", "glob sub/docs/*.md")


def test_a_cmake_source_both_directories_hold_is_the_nested_one(tmp_path, capsys):
    fence = "```bash\ncmake -S x -B build\n```\n"
    files = {"CMakeLists.txt": "project(p)\n", "x/CMakeLists.txt": "", "sub/x/CMakeLists.txt": "", "sub/AGENTS.md": fence,
             "AGENTS.md": "x\n"}
    root = _repo(tmp_path, files)
    assert _claims(root, capsys)[("sub/AGENTS.md", "x")] == ("ok", "sub/x/CMakeLists.txt exists")


def test_a_wildcard_pytest_node_is_read_in_the_nearest_directory_that_has_a_match():
    scan = cast("Scan", SimpleNamespace(file_set={"tests/test_a1.py", "sub/tests/test_a2.py"}, cd_dirs=None, by_name={}))
    hits = node_files.node_files(scan, "sub/AGENTS.md", ["tests/test_a*.py"], [("ok", "glob tests/test_a*.py -> e.g. x")],
                                 ancestors, glob_regex)
    assert hits == ["sub/tests/test_a2.py"]


def test_items_under_a_directory_item_are_read_in_the_nearest_directory_of_that_name(tmp_path, capsys):
    agents = "# sub\n\n- `lib/`\n  - `only_root.h`\n  - `only_sub.h`\n"
    files = {"AGENTS.md": "x\n", "lib/only_root.h": "", "sub/lib/only_sub.h": "", "sub/AGENTS.md": agents}
    got = _claims(_repo(tmp_path, files), capsys)
    assert got[("sub/AGENTS.md", "only_sub.h")] == ("ok", "sub/lib/only_sub.h")
    assert got[("sub/AGENTS.md", "only_root.h")][0] == "fail"


@pytest.mark.parametrize(("files", "expected"), [
    ({"name/x": "", "sub/name": ""}, ("fail", "sub/name is a file, not a directory")),
    ({"name": "", "sub/name/x": ""}, ("ok", "sub/name")),
], ids=["nearest holds a file", "nearest holds a directory"])
def test_a_directory_claim_is_judged_at_the_nearest_base_that_holds_the_name(tmp_path, capsys, files, expected):
    root = _repo(tmp_path, {"AGENTS.md": "x\n", "sub/AGENTS.md": "# sub\n\n- `name/` - a directory\n", **files})
    assert _claims(root, capsys)[("sub/AGENTS.md", "name/")] == expected
