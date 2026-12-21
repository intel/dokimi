# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A bare glob names the match nearest the claim, and in a list item under one that names a directory it is read there
(docs/repo-evaluation-contract.md, section 8, "A bare name"; #1949, #1728)."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import GitTree, WorkTree

HPP = {"a/kern_1.hpp": "x\n", "b/src/kern_2.hpp": "x\n"}


def _write(root, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _claims(scan: Scan, guidance: str) -> dict[str, tuple[str, str, str]]:
    scan.check_file(guidance)
    return {c.claim: (c.status, c.why, c.match) for c in scan.claims}


def _work(root, files: dict[str, str], guidance: str = "AGENTS.md") -> dict[str, tuple[str, str, str]]:
    _write(root, files)
    return _claims(Scan(WorkTree(root), frozenset()), guidance)


def _git(root, files: dict[str, str], gitlink: str) -> dict[str, tuple[str, str, str]]:
    _write(root, {".gitmodules": f'[submodule "m"]\n\tpath = {gitlink}\n\turl = https://example.invalid/m.git\n', **files})
    git = ["git", "-C", str(root)]
    for args in (["init", "-q"], ["add", "-A"], ["update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{gitlink}"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "g"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return _claims(Scan(GitTree(root / ".git", sha), frozenset()), "AGENTS.md")


def test_a_bare_glob_names_the_match_nearest_the_guidance_file(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": "x\n", "b/AGENTS.md": "- Kernels are in `kern_*.hpp`.\n", **HPP}, "b/AGENTS.md")
    assert got["kern_*.hpp"] == ("ok_basename", "bare glob; 2 match(es) in 2 directories, e.g. b/src/kern_2.hpp", "")


def test_a_bare_glob_names_the_match_under_a_directory_its_own_item_names(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": "- `b/` holds `kern_*.hpp`\n", **HPP})
    assert got["kern_*.hpp"][:2] == ("ok_basename", "bare glob; 2 match(es) in 2 directories, e.g. b/src/kern_2.hpp")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_bare_glob_names_a_match_inside_a_submodule_last(tmp_path):
    got = _git(tmp_path, {"AGENTS.md": "See `mod*.txt`.\n", "z/mod_x.txt": "x\n"}, "a/mod.txt")  # path order: a/mod.txt first
    assert got["mod*.txt"][:2] == ("ok_basename", "bare glob; 2 match(es) in 2 directories, e.g. z/mod_x.txt")


def test_a_bare_glob_with_a_trailing_slash_names_a_directory_not_a_nearer_file(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": "- See `kern_*/` and `lib_*/`.\n", "kern_a": "x\n", "src/kern_b/x.hpp": "x\n", "lib_a": "x\n"})
    assert got["kern_*/"][:2] == ("ok_basename", "bare glob; 1 match(es) in 1 directory, e.g. src/kern_b")
    assert got["lib_*/"][0] == "unresolved"


DIR_ITEM = "- Sources in `mkl/`\n  - `gone_*.py`\n  - `gone.py`\n"
GLOB_RULE = "mkl/ exists but nothing in it matches gone_*.py; a bare glob in a list item under one that names mkl/ is read there"


def test_a_bare_glob_under_a_directory_item_fails_when_nothing_there_matches(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": DIR_ITEM, "mkl/a.py": "x\n", "other/gone_x.py": "x\n", "other/gone.py": "x\n"})
    assert got["gone_*.py"] == ("fail", GLOB_RULE, "")
    assert got["gone.py"][:2] == ("fail", "mkl/ exists but mkl/gone.py does not; a bare name in a list item under one that names mkl/ is read there")


def test_a_bare_glob_under_a_directory_item_is_ok_naming_the_match_there(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": DIR_ITEM, "mkl/gone_y.py": "x\n", "mkl/gone.py": "x\n", "a/gone_x.py": "x\n"})
    assert got["gone_*.py"] == ("ok", "glob mkl/gone_*.py -> e.g. mkl/gone_y.py", "")


def test_a_star_glob_is_read_in_the_directory_of_the_item(tmp_path):
    _write(tmp_path, {"sub/AGENTS.md": "x\n", "sub/ci/build.yml": "x\n", "sub/other/a1.yml": "x\n"})
    got = Scan(WorkTree(tmp_path), frozenset()).resolve_path("sub/AGENTS.md", "a*.yml", prose=True, under="sub/ci")
    assert got == ("fail", "sub/ci/ exists but nothing in it matches a*.yml; a bare glob in a list item under one that names sub/ci/ is read there")


def test_a_bare_glob_under_an_item_naming_two_directories_keeps_ok_basename(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": "- `mkl/` and `other/`\n  - `gone_*.py`\n", "mkl/a.py": "x\n", "other/gone_x.py": "x\n"})
    assert got["gone_*.py"][:2] == ("ok_basename", "bare glob; 1 match(es) in 1 directory, e.g. other/gone_x.py")


def test_a_gitignored_probe_settles_a_bare_glob_under_a_directory_item_as_for_a_name(tmp_path):
    got = _work(tmp_path, {"AGENTS.md": DIR_ITEM, "mkl/a.py": "x\n", "other/gone_x.py": "x\n", "mkl/gone.py": "x\n",
                           ".gitignore": "gone_*.py\n!gone_*.py/\n"})  # ignored as a file; a directory of that name is re-included
    assert got["gone_*.py"][:2] == ("unresolved", f"{GLOB_RULE}; .gitignore:1 (`gone_*.py`) ignores it, so it is likely generated rather than tracked")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_bare_glob_under_a_submodule_directory_item_stays_unresolved(tmp_path):
    got = _git(tmp_path, {"AGENTS.md": "- `third_party/mod/`\n  - `conf*.toml`\n", "other/conf.toml": "x\n"}, "third_party/mod")
    assert got["conf*.toml"][:2] == ("unresolved", "inside the submodule third_party/mod, which this snapshot does not hold")


def test_a_bare_glob_under_a_link_to_a_directory_with_a_wildcard_in_its_name_is_read_in_that_directory_only(tmp_path):
    _write(tmp_path, {"AGENTS.md": "- `owner/`\n  - `gen_*.cfg`\n", "src/pkg?/keep.txt": "x\n", "src/pkga/gen_a.cfg": "x\n"})
    (tmp_path / "owner").symlink_to("src/pkg?")
    got = _claims(Scan(WorkTree(tmp_path), frozenset()), "AGENTS.md")
    assert got["gen_*.cfg"][:2] == ("fail", "owner/ exists but nothing in it matches gen_*.cfg; a bare glob in a list item under one that names owner/ is read there")


@pytest.mark.parametrize("target", [".", "src/.."])
def test_a_bare_glob_under_a_link_to_the_root_names_the_match_at_the_root(tmp_path, target):
    _write(tmp_path, {"AGENTS.md": "- Sources in `owner/`\n  - `gen_*.cfg`\n", "gen_a.cfg": "x\n", "src/b.txt": "x\n"})
    (tmp_path / "owner").symlink_to(target)
    got = _claims(Scan(WorkTree(tmp_path), frozenset()), "AGENTS.md")
    assert got["gen_*.cfg"] == ("ok", "glob owner/gen_*.cfg -> e.g. owner/gen_a.cfg", "")


def test_a_glob_a_nested_guidance_file_finds_in_its_own_directory_gets_no_dependency_a_root_file_found(tmp_path):
    # the reason of a glob names no base: `numpy` is a declared dependency at the root and the directory `sub/numpy` below `sub/`
    glob = "- `numpy/random/*.py`\n"
    _write(tmp_path, {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["numpy"]\n', "AGENTS.md": glob, "sub/AGENTS.md": glob, "sub/numpy/core.py": "x\n"})
    scan = Scan(WorkTree(tmp_path), frozenset())
    for file in ("AGENTS.md", "sub/AGENTS.md"):
        scan.check_file(file)
    root, nested = scan.claims
    assert (root.file, root.dependency) == ("AGENTS.md", {"name": "numpy", "source": "pyproject.toml", "table": "[project].dependencies"})
    assert (nested.file, nested.why, nested.dependency) == ("sub/AGENTS.md", "glob numpy/random/*.py matches nothing in the tree; a build may create it", None)


def test_a_bare_glob_under_a_linked_directory_item_names_the_match_below_the_link(tmp_path):
    _write(tmp_path, {"AGENTS.md": "- `owner/`\n  - `gen_*.cfg`\n", "src/pkg/gen_a.cfg": "x\n"})
    (tmp_path / "owner").symlink_to("src/pkg")
    got = _claims(Scan(WorkTree(tmp_path), frozenset()), "AGENTS.md")
    assert got["gen_*.cfg"] == ("ok", "glob owner/gen_*.cfg -> e.g. owner/gen_a.cfg", "")
