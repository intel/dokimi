# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A folder of a skill is another skill when it holds a SKILL.md regular file. A directory named SKILL.md is not one,
so the content, command and script walks of the enclosing skill must agree on it (R16-1)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from dokimi.external.command_checks import _bundled_texts
from dokimi.external.content_checks import _text_files
from dokimi.external.script_checks import _bundled_files

SKILL = "---\nname: sk\ndescription: Use when testing sk.\n---\nBody.\n"


def _tree(root: Path) -> Path:
    """A skill whose folder ``x`` holds a directory named SKILL.md and a note; ``y`` holds a real SKILL.md."""
    skill = root / "sk"
    (skill / "x" / "SKILL.md").mkdir(parents=True)
    (skill / "x" / "notes.md").write_text("a note\n", encoding="utf-8")
    (skill / "y").mkdir()
    (skill / "y" / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (skill / "y" / "deep.md").write_text("another skill's note\n", encoding="utf-8")
    (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
    return skill


def test_content_walk_reads_folder_holding_only_a_directory_named_skill_md(tmp_path: Path) -> None:
    skill = _tree(tmp_path)
    names = {p.relative_to(skill).as_posix() for p in _text_files(skill)}
    assert "x/notes.md" in names


def test_command_walk_reads_folder_holding_only_a_directory_named_skill_md(tmp_path: Path) -> None:
    skill = _tree(tmp_path)
    rels = {rel for rel, _text in _bundled_texts(skill)}
    assert "x/notes.md" in rels


def test_script_walk_reads_folder_holding_only_a_directory_named_skill_md(tmp_path: Path) -> None:
    skill = _tree(tmp_path)
    names = {p.relative_to(skill).as_posix() for p in _bundled_files(skill, skill)}
    assert "x/notes.md" in names


def test_all_three_walks_leave_out_another_skill_folder(tmp_path: Path) -> None:
    skill = _tree(tmp_path)
    content = {p.relative_to(skill).as_posix() for p in _text_files(skill)}
    commands = {rel for rel, _text in _bundled_texts(skill)}
    scripts = {p.relative_to(skill).as_posix() for p in _bundled_files(skill, skill)}
    for seen in (content, commands, scripts):
        assert not any(name.startswith("y/") for name in seen)


def test_holds_skill_md_requires_a_regular_file(tmp_path: Path) -> None:
    from dokimi.external.skill_folder import holds_skill_md

    real = tmp_path / "real"
    real.mkdir()
    (real / "SKILL.md").write_text(SKILL, encoding="utf-8")
    as_dir = tmp_path / "as_dir"
    (as_dir / "SKILL.md").mkdir(parents=True)
    empty = tmp_path / "empty"
    empty.mkdir()
    missing = tmp_path / "missing"

    assert holds_skill_md(real) is True
    assert holds_skill_md(as_dir) is False
    assert holds_skill_md(empty) is False
    assert holds_skill_md(missing) is False


def test_holds_skill_md_is_false_for_a_folder_it_cannot_stat(tmp_path: Path) -> None:
    from dokimi.external.skill_folder import holds_skill_md

    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "SKILL.md").write_text(SKILL, encoding="utf-8")
    locked.chmod(0o000)
    try:
        if os.access(locked, os.R_OK | os.X_OK) or (hasattr(os, "geteuid") and os.geteuid() == 0):
            pytest.skip("the process can stat a mode 000 folder (root, or a file system without modes)")
        assert holds_skill_md(locked) is False
    finally:
        locked.chmod(0o755)
