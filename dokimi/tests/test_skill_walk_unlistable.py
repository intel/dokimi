# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1208: a walk for ``SKILL.md`` files raises the ``OSError`` of a directory it cannot list, or reports it as an
error row, where it left the directory out and the skills under it went missing with no error.

``docs/external-content.md``: a folder that cannot be listed is an error, never a smaller tree (#1168).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Iterator

import pytest

from dokimi.commands.catalog_novelty import _items
from dokimi.commands.catalog_scan import skill_row
from dokimi.external.catalog import _scan_skill_files
from dokimi.external.validate import review_skills
from dokimi.skills.formats import detect_skill_packages
from dokimi.skills.loader import discover_skills, walk_skill_files
from dokimi.treatments.factory import create_treatment


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: Use when testing {name}.\n---\nBody.\n"


@contextlib.contextmanager
def unlistable(directory: Path) -> Iterator[Path]:
    """``directory`` with mode 111 (searchable, not listable); skips when the process can still list it."""
    directory.chmod(0o111)
    try:
        if os.access(directory, os.R_OK):
            pytest.skip("the process lists a mode 111 directory (root, or a file system with no modes)")
        yield directory
    finally:
        directory.chmod(0o755)


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    for rel, name in (("a", "s"), ("sub/x", "t")):
        (root / rel).mkdir(parents=True)
        (root / rel / "SKILL.md").write_text(_skill(name), encoding="utf-8")
    return root


def test_the_walk_raises_for_a_directory_it_cannot_list(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"), pytest.raises(PermissionError) as raised:
        walk_skill_files(root)
    assert raised.value.filename == str(root / "sub")


def test_the_walk_hands_a_directory_it_cannot_list_to_onerror_and_goes_on(tmp_path: Path):
    root = _root(tmp_path)
    failed: list[OSError] = []
    with unlistable(root / "sub"):
        found = walk_skill_files(root, onerror=failed.append)
    assert [p.relative_to(root).as_posix() for p in found] == ["a/SKILL.md"]
    assert [e.filename for e in failed] == [str(root / "sub")]


def test_discover_skills_and_the_formats_table_raise_for_a_directory_they_cannot_list(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"):
        with pytest.raises(PermissionError, match="sub"):
            discover_skills(root)
        with pytest.raises(PermissionError, match="sub"):
            detect_skill_packages(root)


def test_a_skill_catalog_arm_refuses_a_folder_with_a_directory_it_cannot_list(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"), pytest.raises(ValueError, match="'skill-catalog:' folder cannot be listed.*sub"):
        create_treatment(f"skill-catalog:{root}")


def test_the_catalog_scan_gives_an_error_row_for_a_directory_it_cannot_list(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"):
        entries = _scan_skill_files(root)
    assert [(e.name, e.path, e.loaded) for e in entries] == [("s", root / "a", True), ("sub", root / "sub", False)]
    error = entries[1].error or ""
    assert f"{root / 'sub'} cannot be listed" in error and "skills under it may be missing" in error


def test_the_error_row_of_a_directory_it_cannot_list_is_a_scan_row_with_state_error(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"):
        entries = _scan_skill_files(root)
        reviews = review_skills(entries)
        row = skill_row(entries[1], reviews[1])
    assert reviews[1] is None
    assert (row["name"], row["relpath"], row["state"], row["skill_sha256"]) == ("sub", "sub", "error", None)
    assert "cannot be listed" in row["error"]


def test_a_folder_inside_a_skill_that_cannot_be_listed_is_the_skills_error_not_a_row_of_its_own(tmp_path: Path):
    root = _root(tmp_path)
    (root / "a" / "refs").mkdir()
    with unlistable(root / "a" / "refs"):
        entries = _scan_skill_files(root)
        items = _items(root, None)
    assert [(e.name, e.loaded) for e in entries] == [("a", False), ("t", True)]
    assert "refs" in (entries[0].error or "")
    assert [(i.key, i.error is None) for i in items] == [("a", False), ("sub/x", True)]


def test_the_scan_leaves_a_directory_under_a_template_it_cannot_list_out(tmp_path: Path):
    root = _root(tmp_path)
    (root / "template" / "inner").mkdir(parents=True)
    notes: list[str] = []
    with unlistable(root / "template" / "inner"):
        entries = _scan_skill_files(root, notes)
    assert [e.name for e in entries] == ["s", "t"] and notes == []


def test_discover_skills_leaves_a_directory_under_a_template_it_cannot_list_out(tmp_path: Path):
    root = _root(tmp_path)
    (root / "template" / "inner").mkdir(parents=True)
    with unlistable(root / "template" / "inner"):
        assert [s.name for s in discover_skills(root)] == ["s", "t"]
        with unlistable(root / "sub"), pytest.raises(PermissionError, match="sub"):
            discover_skills(root)


def _root_skill(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / ".claude" / "skills" / "x").mkdir(parents=True)
    (root / "SKILL.md").write_text(_skill("top"), encoding="utf-8")
    (root / ".claude" / "skills" / "x" / "SKILL.md").write_text(_skill("x"), encoding="utf-8")
    return root


def test_a_hidden_folder_of_a_checkout_root_skill_that_cannot_be_listed_is_an_error_row(tmp_path: Path):
    root = _root_skill(tmp_path)
    with unlistable(root / ".claude"):
        entries = _scan_skill_files(root)
        items = _items(root, None)
    assert [(e.name, e.loaded) for e in entries] == [(".claude", False), ("top", True)]
    assert "skills under it may be missing" in (entries[0].error or "")
    assert [(i.key, i.error is None) for i in items] == [(".claude", False), (".", True)]


def test_a_hidden_folder_of_a_nested_skill_that_cannot_be_listed_is_an_error_row(tmp_path: Path):
    root = _root(tmp_path)
    (root / "a" / ".h" / "n").mkdir(parents=True)
    (root / "a" / ".h" / "n" / "SKILL.md").write_text(_skill("n"), encoding="utf-8")
    with unlistable(root / "a" / ".h"):
        entries = _scan_skill_files(root)
    assert [(e.name, e.loaded) for e in entries] == [(".h", False), ("s", True), ("t", True)]


def test_a_folder_of_a_skill_that_fails_before_it_lists_is_an_error_row_of_its_own(tmp_path: Path):
    root = _root(tmp_path)
    (root / "a" / "refs").mkdir()
    (root / "a" / "SKILL.md").write_text("", encoding="utf-8")
    with unlistable(root / "a" / "refs"):
        entries = _scan_skill_files(root)
    assert [(e.name, e.loaded) for e in entries] == [("a", False), ("refs", False), ("t", True)]
    assert "no frontmatter" in (entries[0].error or "")


def test_a_folder_that_cannot_be_listed_in_a_skill_of_an_unsupported_host_is_an_error_row(tmp_path: Path):
    root = tmp_path / "root"
    refs = root / ".cursor" / "skills" / "sk" / "refs"
    refs.mkdir(parents=True)
    (refs.parent / "SKILL.md").write_text(_skill("sk"), encoding="utf-8")
    with unlistable(refs):
        entries = _scan_skill_files(root)
        row = skill_row(entries[0], review_skills(entries)[0])
    assert (row["name"], row["state"]) == ("sk", "error")
    assert f"{refs} cannot be listed" in row["error"]
    assert "unsupported-skill-format" in {f["code"] for f in row["findings"]}


def test_a_readable_unsupported_host_skill_in_a_folder_named_cannot_be_listed_is_still_skipped(tmp_path: Path):
    plain = tmp_path / "cannot be listed" / ".cursor" / "skills" / "sk"
    plain.mkdir(parents=True)
    (plain / "SKILL.md").write_text("Plain notes, no frontmatter.\n", encoding="utf-8")
    entries = _scan_skill_files(tmp_path / "cannot be listed")
    row = skill_row(entries[0], review_skills(entries)[0])
    assert (entries[0].loaded, entries[0].unlisted, row["state"]) == (False, False, "skipped")


def test_catalog_novelty_leaves_a_skill_md_that_is_a_directory_out(tmp_path: Path):
    root = _root(tmp_path)
    (root / "d" / "SKILL.md").mkdir(parents=True)
    assert [i.key for i in _items(root, None)] == ["a", "sub/x"]


def test_catalog_novelty_gives_an_error_item_for_a_directory_it_cannot_list(tmp_path: Path):
    root = _root(tmp_path)
    with unlistable(root / "sub"):
        items = _items(root, None)
    assert [(i.key, i.name, i.error is None) for i in items] == [("a", "s", True), ("sub", "sub", False)]
    assert items[1].sha256 is None and "cannot be listed" in (items[1].error or "")
    assert items[1].directory == root / "sub"
