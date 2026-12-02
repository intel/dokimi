# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1209: the command, content and script checks give a ``bundle-file-unchecked`` note for a folder of the skill they
cannot list, where their ``os.walk`` left it out and its files read as checked.

``docs/external-content.md``: ``bundle-file-unchecked`` says when the search for a bundled file's name is incomplete.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Iterator

import pytest

from dokimi.external import review_skill_dir
from dokimi.external.catalog import _scan_skill_files
from dokimi.external.command_checks import _bundled_texts, command_findings
from dokimi.external.content_checks import _text_files, skill_md_content_findings
from dokimi.external.findings import Finding
from dokimi.external.unlisted import note_unchecked
from dokimi.external.script_checks import _bundled_files
from dokimi.external.validate import review_skills

SKILL = "---\nname: sk\ndescription: Use when testing sk.\n---\nBody.\n"
SKILL_MD_EMPTY = ""


@contextlib.contextmanager
def unlistable(*directories: Path) -> Iterator[None]:
    """Each directory with mode 111 (searchable, not listable); skips when the process can still list one."""
    for directory in directories:
        directory.chmod(0o111)
    try:
        if any(os.access(directory, os.R_OK) for directory in directories):
            pytest.skip("the process lists a mode 111 directory (root, or a file system with no modes)")
        yield
    finally:
        for directory in directories:
            directory.chmod(0o755)


def _skill(base: Path, skill_md: str = SKILL, **files: str) -> Path:
    """``base/sk`` with its ``SKILL.md`` and the files (keyed by path, ``__`` for ``/``)."""
    skill = base / "sk"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(skill_md, encoding="utf-8")
    for key, text in files.items():
        path = skill / key.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return skill


def _notes(root: Path) -> list[str]:
    reviews = review_skills(_scan_skill_files(root))
    return [f.message for review in reviews if review is not None for f in review.findings if f.code == "bundle-file-unchecked"]


def test_each_walk_returns_the_listable_files_and_names_the_folder_it_cannot_list(tmp_path: Path):
    skill = _skill(tmp_path, **{"refs__a.md": "a", ".h__a.sh": "echo a\n", "ok__b.md": "b"})
    seen: dict[str, list[str]] = {"command": [], "content": [], "script": []}
    with unlistable(skill / "refs", skill / ".h"):
        texts = [rel for rel, _ in _bundled_texts(skill, seen["command"])]
        text_files = [p.relative_to(skill).as_posix() for p in _text_files(skill, seen["content"])]
        files = [p.relative_to(skill).as_posix() for p in _bundled_files(skill, skill.resolve(), seen["script"])]
    assert texts == ["ok/b.md"]
    assert text_files == ["SKILL.md", "ok/b.md"]
    assert files == ["SKILL.md", "ok/b.md"]
    assert {check: sorted(folders) for check, folders in seen.items()} == {
        "command": ["refs"], "content": ["refs"], "script": [".h", "refs"]}


def test_a_walk_with_no_list_to_fill_still_leaves_the_folder_out(tmp_path: Path):
    skill = _skill(tmp_path, **{"refs__a.md": "a", "ok__b.md": "b"})
    with unlistable(skill / "refs"):
        assert [rel for rel, _ in _bundled_texts(skill)] == ["ok/b.md"]
        assert [p.name for p in _text_files(skill)] == ["SKILL.md", "b.md"]
        assert [p.name for p in _bundled_files(skill, skill.resolve())] == ["SKILL.md", "b.md"]


def test_the_review_of_a_skill_with_a_hidden_folder_it_cannot_list_has_a_script_check_note(tmp_path: Path):
    skill = _skill(tmp_path / "root", **{".h__a.sh": "echo a\n"})
    with unlistable(skill / ".h"):
        notes = _notes(skill.parent)
    assert notes == ["the script check did not read .h: the folder cannot be listed"]


def test_the_note_of_the_unreferenced_check_and_this_one_are_one_note(tmp_path: Path):
    skill = _skill(tmp_path / "root", **{".h__a.sh": "echo a\n", "docs__notes.md": "unnamed\n"})
    with unlistable(skill / ".h"):
        [note] = _notes(skill.parent)
    assert note.startswith("the bundled-file check did not count: a folder cannot be listed")
    assert note.endswith("; the script check did not read .h: the folder cannot be listed")


def test_the_note_names_each_folder_of_a_check_that_could_not_be_listed(tmp_path: Path):
    skill = _skill(tmp_path / "root", **{".b__a.sh": "echo a\n", ".a__a.sh": "echo a\n"})
    with unlistable(skill / ".a", skill / ".b"):
        notes = _notes(skill.parent)
    assert notes == ["the script check did not read .a, .b: each folder cannot be listed"]


def test_a_review_of_a_listable_skill_has_no_unchecked_note(tmp_path: Path):
    _skill(tmp_path / "root", **{".h__a.sh": "echo a\n", "refs__a.md": "a\n"})
    assert _notes(tmp_path / "root") == []


def test_a_note_joins_the_one_already_there_after_other_findings():
    findings = [Finding("warn", "other", "m"), Finding("note", "bundle-file-unchecked", "first")]
    note_unchecked(findings, command=["refs"], content=[])
    assert [(f.code, f.message) for f in findings] == [
        ("other", "m"), ("bundle-file-unchecked", "first; the command check did not read refs: the folder cannot be listed")]


def test_a_skill_that_fails_on_its_frontmatter_before_it_lists_keeps_the_note_of_a_folder_it_cannot_list(tmp_path: Path):
    skill = _skill(tmp_path / "root", SKILL_MD_EMPTY, refs__a="a\n")
    with unlistable(skill / "refs"):
        notes = _notes(skill.parent)
    assert notes == ["the content check did not read refs: the folder cannot be listed"]


def test_the_command_check_names_every_folder_it_could_not_list(tmp_path: Path):
    skill = _skill(tmp_path, **{"one__a.md": "a", "two__a.md": "a"})
    seen: list[str] = []
    with unlistable(skill / "one", skill / "two"):
        command_findings(skill / "SKILL.md", at_root=False, unlisted=seen)
    assert sorted(seen) == ["one", "two"]


def test_content_findings_of_the_files_it_can_read_stay_when_a_folder_cannot_be_listed(tmp_path: Path):
    skill = _skill(tmp_path, **{"refs__a.md": "a", "ok__b.md": "gpt-3.5-turbo\n"})
    seen: list[str] = []
    with unlistable(skill / "refs"):
        hits = skill_md_content_findings(skill / "SKILL.md", unlisted=seen)
    assert [code for code, _ in hits] == ["legacy-model-id"] and seen == ["refs"]


def test_an_unloaded_skill_reviewed_alone_gets_a_command_and_content_note(tmp_path: Path):
    skill = tmp_path / ".opencode" / "skills" / "x"
    (skill / "refs").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Install\n\nRun it.\n", encoding="utf-8")
    (skill / "refs" / "a.md").write_text("a\n", encoding="utf-8")
    with unlistable(skill / "refs"):
        review = review_skill_dir(skill)
    [note] = [f for f in review.findings if f.code == "bundle-file-unchecked"]
    assert note.level == "note"
    assert note.message == ("the command check did not read refs: the folder cannot be listed; "
                            "the content check did not read refs: the folder cannot be listed")


def test_a_standalone_review_reads_the_bundled_scripts(tmp_path: Path):
    skill = _skill(tmp_path, **{"scripts__setup.sh": "pip install requests\n"})
    assert "install-unpinned" in {f.code for f in review_skill_dir(skill).findings}


def test_an_unloaded_skill_without_frontmatter_gets_a_content_note(tmp_path: Path):
    skill = tmp_path / "x"
    (skill / "refs").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Install\n\nRun it.\n", encoding="utf-8")
    (skill / "refs" / "a.md").write_text("a\n", encoding="utf-8")
    with unlistable(skill / "refs"):
        review = review_skill_dir(skill)
    notes = [f.message for f in review.findings if f.code == "bundle-file-unchecked"]
    assert notes == ["the content check did not read refs: the folder cannot be listed"]
    assert "not-a-skill-no-frontmatter" in {f.code for f in review.findings}
