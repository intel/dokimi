# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1480: ``catalog provenance`` exits 2 for a directory above the skills that cannot be listed, where it skipped the
scan's error row for it and printed a smaller table. The directories have mode 111."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.files import InputError
from tests.test_unlistable_sites import FRONTMATTER, unlistable


def _root(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "root"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _provenance(tmp_path: Path, root: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    manifest = tmp_path / "up.json"
    manifest.write_text(json.dumps({
        "schema": "dokimi.upstream.v1", "name": "acme",
        "head": {"commit": "abc123", "date": "2026-06-01T00:00:00+00:00"},
        "skills": [{"path": "skills/demo/SKILL.md", "content": FRONTMATTER}],
    }), encoding="utf-8")
    args = build_parser().parse_args(["catalog", "provenance", "--root", str(root), "--upstream-manifest",
                                      str(manifest), "--format", "json"])
    args.func(args)
    return sorted(row["skill"] for row in json.loads(capsys.readouterr().out)["skills"])


def test_provenance_of_a_listable_root_gives_one_row_per_skill(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "sub/x/SKILL.md": FRONTMATTER})
    assert _provenance(tmp_path, root, capsys) == ["a", "sub/x"]


@pytest.mark.parametrize("mode", [0o111, 0o000])
@pytest.mark.parametrize("manifest", [False, True])
def test_provenance_refuses_a_directory_above_the_skills_that_cannot_be_listed(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], manifest: bool, mode: int):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "sub/x/SKILL.md": FRONTMATTER})
    if manifest:
        (root / "skills.yaml").write_text("skills:\n  - name: demo\n    catalog_path: a\n", encoding="utf-8")
    with unlistable(root / "sub", mode), pytest.raises(InputError, match=r"--root: .*root/sub cannot be listed"):
        _provenance(tmp_path, root, capsys)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("manifest", [False, True])
@pytest.mark.parametrize("kind", ["directory", "dangling link"])
def test_provenance_refuses_an_unlistable_folder_whose_skill_md_is_no_file(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], manifest: bool, kind: str):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "sub/x/SKILL.md": FRONTMATTER})
    if kind == "directory":
        (root / "sub/SKILL.md").mkdir()
    else:
        (root / "sub/SKILL.md").symlink_to("nowhere")
    if manifest:
        (root / "skills.yaml").write_text("skills:\n  - name: demo\n    catalog_path: a\n", encoding="utf-8")
    with unlistable(root / "sub"), pytest.raises(InputError, match=r"--root: .*root/sub cannot be listed"):
        _provenance(tmp_path, root, capsys)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("manifest", [False, True])
def test_provenance_refuses_an_unlistable_folder_whose_skill_md_is_a_link_out_of_the_root(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], manifest: bool):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "sub/x/SKILL.md": FRONTMATTER})
    outside = tmp_path / "outside.md"
    outside.write_text(FRONTMATTER, encoding="utf-8")
    (root / "sub/SKILL.md").symlink_to(outside)
    if manifest:
        (root / "skills.yaml").write_text("skills:\n  - name: demo\n    catalog_path: a\n", encoding="utf-8")
    with unlistable(root / "sub"), pytest.raises(InputError, match=r"--root: .*root/sub cannot be listed"):
        _provenance(tmp_path, root, capsys)
    assert capsys.readouterr().out == ""


def test_provenance_refuses_an_unlistable_folder_when_the_skill_md_lookup_raises(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch):
    """Python 3.11 and 3.12 raise PermissionError from ``is_file`` for a name inside a folder with mode 000."""
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "sub/x/SKILL.md": FRONTMATTER})
    is_file = Path.is_file

    def raising(self: Path) -> bool:
        if self.name == "SKILL.md" and self.parent.name == "sub":
            raise PermissionError(13, "Permission denied", str(self))
        return is_file(self)

    monkeypatch.setattr(Path, "is_file", raising)
    with unlistable(root / "sub"), pytest.raises(InputError, match=r"--root: .*root/sub cannot be listed"):
        _provenance(tmp_path, root, capsys)


def test_provenance_keeps_a_skill_whose_own_folder_cannot_be_listed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER, "a/references/r.md": "r"})
    with unlistable(root / "a/references"):
        assert _provenance(tmp_path, root, capsys) == ["a"]


def test_provenance_skips_a_manifest_entry_with_no_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root = _root(tmp_path, {"a/SKILL.md": FRONTMATTER})
    (root / "skills.yaml").write_text(
        "skills:\n  - name: demo\n    catalog_path: a\n  - name: gone\n    catalog_path: gone\n", encoding="utf-8")
    assert _provenance(tmp_path, root, capsys) == ["a"]
