# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1479: the skill arm's link check refuses a folder it cannot list, where ``os.walk`` with no ``onerror`` skipped it
and ``build_plugin`` failed in the copy with a ``shutil.Error``. The folders have mode 111."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.harnesses import skill_treatment
from dokimi.harnesses.skill_treatment import _check_link_loops, build_plugin, check_skill
from tests.test_unlistable_sites import FRONTMATTER, unlistable


def _skill(root: Path, files: dict[str, str]) -> Path:
    for rel, text in {"SKILL.md": FRONTMATTER, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _skill_with_link_out(tmp_path: Path, folder: str) -> Path:
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    skill = _skill(tmp_path / "skill", {})
    (skill / folder).mkdir(parents=True)
    try:
        (skill / folder / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    return skill


@pytest.mark.parametrize("folder", [".h", "node_modules", "__pycache__"])
def test_check_skill_refuses_a_hidden_or_vendored_folder_it_cannot_list(tmp_path: Path, folder: str):
    skill = _skill_with_link_out(tmp_path, folder)
    with unlistable(skill / folder), pytest.raises(ValueError, match=rf"skill folder .*{folder} cannot be listed \(\S.*\), so the links"):
        check_skill(skill)


def test_check_skill_refuses_a_folder_below_pycache_it_cannot_list(tmp_path: Path):
    skill = _skill_with_link_out(tmp_path, "__pycache__/sub")
    with unlistable(skill / "__pycache__/sub"), pytest.raises(ValueError, match=r"skill folder .*sub cannot be listed"):
        check_skill(skill)


def test_check_skill_leaves_a_folder_below_a_listable_hidden_one_to_load_skill(tmp_path: Path):
    skill = _skill_with_link_out(tmp_path, ".h/sub")
    with unlistable(skill / ".h/sub"), pytest.raises(ValueError, match="cannot load skill.*sub"):
        check_skill(skill)


def test_build_plugin_refuses_before_the_copy_of_a_folder_it_cannot_list(tmp_path: Path):
    skill = _skill_with_link_out(tmp_path, ".h")
    dest = tmp_path / "plugin"
    with unlistable(skill / ".h"), pytest.raises(ValueError, match=r"\.h cannot be listed"):
        build_plugin(skill, dest)
    assert not (dest / "skills").exists()


def test_check_skill_passes_a_listable_hidden_folder_with_a_harmless_file(tmp_path: Path):
    assert check_skill(_skill(tmp_path / "skill", {".h/note.txt": "x"})) == "demo"


def test_check_skill_leaves_a_folder_load_skill_refuses_to_it(tmp_path: Path):
    skill = _skill(tmp_path / "skill", {"references/a.md": "a"})
    with unlistable(skill / "references"), pytest.raises(ValueError, match="cannot load skill.*references"):
        check_skill(skill)


def test_the_link_walk_refuses_a_hidden_folder_it_cannot_list_before_the_loop_check(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_treatment, "_check_link_loops", lambda *_: None)
    skill = _skill_with_link_out(tmp_path, ".h")
    with unlistable(skill / ".h"), pytest.raises(ValueError, match=r"skill folder .*\.h cannot be listed"):
        skill_treatment._check_links(skill)


def test_the_loop_check_refuses_a_hidden_folder_it_cannot_list(tmp_path: Path):
    skill = _skill(tmp_path / "skill", {".h/note.txt": "x", "references/a.md": "a"})
    _check_link_loops(skill, skill.resolve())
    with unlistable(skill / ".h"), pytest.raises(ValueError, match=r"skill folder .*\.h cannot be listed"):
        _check_link_loops(skill, skill.resolve())
    with unlistable(skill / "references"):
        _check_link_loops(skill, skill.resolve())  # load_skill refuses it, naming it
