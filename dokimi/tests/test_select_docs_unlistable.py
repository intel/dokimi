# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1383: ``select_docs`` raises for a directory its include pattern has to list and cannot, where ``Path.glob`` left
the directory out and the smaller set was counted against ``min_docs``. The directories have mode 111."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.runner import spec
from dokimi.runner.spec import DocSelectionError, select_docs
from tests.test_unlistable_sites import unlistable


def _docs(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    for rel in ("docs/top.md", "docs/sub/a.md", "docs/sub/deep/x.md", "other/o.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(rel, encoding="utf-8")
    return root


def _names(root: Path, include: list[str], exclude: list[str] | None = None) -> list[str]:
    return sorted(p.name for p in select_docs(root, {"include": include, "exclude": exclude or []}))


def test_select_docs_of_a_listable_tree_gives_every_document(tmp_path: Path):
    assert _names(_docs(tmp_path), ["docs/**/*.md"]) == ["a.md", "top.md", "x.md"]


def test_select_docs_names_a_directory_the_pattern_walks_and_cannot_list(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub: \S"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": [], "min_docs": 1})


def test_select_docs_does_not_count_the_smaller_set_against_min_docs(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match="cannot list") as caught:
        select_docs(root, {"include": ["docs/**/*.md"], "min_docs": 3})
    assert "min_docs" not in str(caught.value)


def test_select_docs_ignores_an_unlistable_directory_outside_the_pattern(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "other"):
        assert _names(root, ["docs/**/*.md"]) == ["a.md", "top.md", "x.md"]


def test_select_docs_ignores_an_unlistable_directory_no_match_can_lie_under(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub/deep"):
        assert _names(root, ["docs/*/a.md"]) == ["a.md"]


def test_select_docs_looks_up_a_literal_last_name_in_a_directory_it_cannot_list(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/*/a.md"]) == ["a.md"]
        with pytest.raises(DocSelectionError, match="docs/sub"):
            select_docs(root, {"include": ["docs/sub/*.md"]})


def test_select_docs_does_not_list_a_path_the_pattern_only_names(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/sub", "docs/top.md"]) == ["top.md"]
        assert _names(root, ["docs/sub/a.md"]) == ["a.md"]


def test_select_docs_of_a_pattern_under_a_missing_directory_selects_nothing(tmp_path: Path):
    assert _names(_docs(tmp_path), ["nothere/**/*.md"]) == []


def test_select_docs_lists_a_linked_directory_that_stays_inside_the_root(tmp_path: Path):
    root = _docs(tmp_path)
    try:
        (root / "alias").symlink_to(root / "docs", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match="alias/sub"):
        select_docs(root, {"include": ["alias/**/*.md"]})


def test_select_docs_does_not_list_a_linked_directory_outside_the_root(tmp_path: Path):
    root = _docs(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.md").write_text("o", encoding="utf-8")
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    assert _names(root, ["docs/**/*.md", "link/*.md"]) == ["a.md", "top.md", "x.md"]
    with unlistable(outside), pytest.raises(DocSelectionError, match=r"cannot list .*link: \S"):
        select_docs(root, {"include": ["docs/**/*.md", "link/*.md"]})


def test_select_docs_does_not_list_a_directory_a_dotdot_pattern_leaves_the_root_for(tmp_path: Path):
    root = _docs(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    with unlistable(outside):
        assert _names(root, ["docs/**/*.md", "../outside/**/*.md"]) == ["a.md", "top.md", "x.md"]


def test_select_docs_does_not_list_a_directory_a_literal_path_reaches_through_a_link(tmp_path: Path):
    root = _docs(tmp_path)
    _link(root / "alias", root / "docs/sub")
    with unlistable(root / "docs/sub"):
        assert _names(root, ["alias/a.md"]) == ["a.md"]


def test_select_docs_lists_a_directory_a_link_leads_to_through_a_wildcard_part(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "shared/locked").mkdir(parents=True)
    (root / "shared/locked/b.md").write_text("b", encoding="utf-8")
    (root / "docs/ok").mkdir()
    (root / "docs/ok/c.md").write_text("c", encoding="utf-8")
    _link(root / "docs/alias", root / "shared/locked")
    assert _names(root, ["docs/*/*.md"]) == ["a.md", "b.md", "c.md"]
    with unlistable(root / "shared/locked"), pytest.raises(DocSelectionError, match="cannot list .*alias"):
        select_docs(root, {"include": ["docs/*/*.md"], "min_docs": 1})


def test_select_docs_lists_a_link_the_zero_directory_case_of_a_double_star_reaches(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "shared/locked").mkdir(parents=True)
    _link(root / "docs/alias", root / "shared/locked")
    with unlistable(root / "shared/locked"), pytest.raises(DocSelectionError, match="cannot list .*alias"):
        select_docs(root, {"include": ["docs/**/*/*.md"]})


def test_select_docs_does_not_follow_a_link_through_a_double_star(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "shared/locked").mkdir(parents=True)
    _link(root / "docs/alias", root / "shared/locked")
    with unlistable(root / "shared/locked"):
        assert _names(root, ["docs/**/*.md"]) == ["a.md", "top.md", "x.md"]


def test_select_docs_lists_the_directory_a_pattern_ending_in_a_double_star_covers(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match="docs/sub"):
        select_docs(root, {"include": ["docs/**"]})


def test_select_docs_of_a_pattern_ending_in_a_double_star_over_a_listable_tree_raises_nothing(tmp_path: Path):
    assert set(_names(_docs(tmp_path), ["docs/**"])) <= {"a.md", "top.md", "x.md"}  # files too on 3.13+, none before


def test_select_docs_does_not_enter_a_directory_the_last_wildcard_part_matches(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "docs/dir.md").mkdir()
    with unlistable(root / "docs/dir.md"):
        assert _names(root, ["docs/*.md"]) == ["top.md"]


def test_select_docs_enters_only_the_directories_a_wildcard_part_matches(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "docs/other").mkdir()
    with unlistable(root / "docs/other"):
        assert _names(root, ["docs/s*/*.md"]) == ["a.md"]


def test_select_docs_walks_a_pattern_from_the_root_an_exclude_of_dot_names_does_not_drop(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match="docs/sub"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": [".*"]})


@pytest.mark.parametrize("pattern", ["docs/*/*.md", "docs/*/a.md"])
def test_select_docs_leaves_out_a_link_whose_target_cannot_be_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
):
    """Keep every readable match when a wildcard encounters an inaccessible symlink (#1757)."""
    root = _docs(tmp_path)
    docs = root / "docs"
    (root / "shared/locked/inner").mkdir(parents=True)
    _link(docs / "alias", root / "shared/locked/inner")
    _link(docs / "sibling", docs / "sub")
    scandir = os.scandir

    @contextmanager
    def ordered_scandir(path):
        with scandir(path) as entries:
            # Visit the inaccessible link before either readable path.
            yield iter(sorted(entries, key=lambda entry: entry.name)) if path in (docs, str(docs)) else entries

    monkeypatch.setattr(os, "scandir", ordered_scandir)
    manifest = {"include": [pattern]}
    expected = [docs / "sibling/a.md", docs / "sub/a.md"]
    with unlistable(root / "shared/locked", 0o000):
        assert select_docs(root, manifest) == expected
        # Reproduce the truncated glob on Python versions that skip the inaccessible link.
        with monkeypatch.context() as legacy:
            legacy.setattr(Path, "glob", lambda self, pattern: iter(()))
            assert select_docs(root, manifest) == expected


def test_select_docs_walks_on_through_a_dotdot_that_comes_back_into_the_root(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["../root/docs/**/*.md"], "min_docs": 1})


def test_select_docs_does_not_list_a_directory_outside_the_root_after_a_dotdot_that_comes_back(tmp_path: Path):
    root = _docs(tmp_path)
    (tmp_path / "outside").mkdir()
    with unlistable(tmp_path / "outside"):
        assert _names(root, ["../root/docs/top.md", "../outside/*.md"]) == ["top.md"]


@pytest.mark.parametrize("exclude", [["docs/sub/**"], ["docs/sub"], ["docs/s*"], ["docs/sub/*"], ["docs/**/*.md"]])
def test_select_docs_refuses_an_unlistable_directory_whatever_the_exclude_list_drops(tmp_path: Path, exclude: list[str]):
    root = _docs(tmp_path)
    assert "a.md" not in _names(root, ["docs/**/*.md"], exclude)  # the exclude list drops the directory's documents
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub: \S"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": exclude})


def test_select_docs_refuses_an_unlistable_directory_that_may_hold_a_link_to_a_document_the_exclude_list_keeps(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    (root / "notes").mkdir()
    (root / "notes/included.md").write_text("included", encoding="utf-8")
    (root / "docs/restricted").mkdir()
    try:
        (root / "docs/restricted/alias.md").symlink_to(root / "notes/included.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    include, exclude = ["README.md", "docs/**/*.md"], ["docs/*.md"]
    assert _names(root, include, exclude) == ["README.md", "alias.md"]
    with unlistable(root / "docs/restricted"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/restricted"):
        select_docs(root, {"include": include, "exclude": exclude})


def test_select_docs_refuses_an_excluded_directory_that_can_be_read_but_not_searched(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "docs/archive/old").mkdir(parents=True)
    archive = root / "docs/archive"
    archive.chmod(0o644)
    try:
        if os.access(archive, os.X_OK) or os.access(archive / "old", os.X_OK):
            pytest.skip("the process searches a mode 644 directory (root, or a file system with no modes)")
        with pytest.raises(DocSelectionError, match=r"cannot list .*docs/archive/old"):
            select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/archive/**"]})
    finally:
        archive.chmod(0o755)


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")


@pytest.mark.parametrize("pattern", ["docs/a.md/", "docs/*.md/"])
def test_select_docs_of_a_pattern_ending_in_a_separator_selects_no_file(tmp_path: Path, pattern: str):
    """A trailing separator names directories only, as in `Path.glob`: a file it would name is not selected."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("x", encoding="utf-8")
    with pytest.raises(DocSelectionError, match="min_docs"):
        select_docs(tmp_path, {"include": [pattern], "exclude": [], "min_docs": 1})


def _alias_through_a_link(tmp_path: Path) -> Path:
    """``root/link`` -> ``outside``, whose ``alias.md`` is a link to ``root/docs/top.md`` (#1700)."""
    root = _docs(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (outside / "alias.md").symlink_to(root / "docs/top.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    _link(root / "link", outside)
    return root


def test_select_docs_keeps_a_file_link_back_into_the_root_from_a_listable_linked_directory(tmp_path: Path):
    root = _alias_through_a_link(tmp_path)
    assert _names(root, ["link/*.md"]) == ["alias.md"]


def test_select_docs_refuses_an_unlistable_linked_directory_whose_file_link_may_lead_back_into_the_root(tmp_path: Path):
    root = _alias_through_a_link(tmp_path)
    with unlistable(tmp_path / "outside"), pytest.raises(DocSelectionError, match=r"cannot list .*link: \S") as caught:
        select_docs(root, {"include": ["link/*.md"], "min_docs": 1})
    assert "min_docs" not in str(caught.value)


def test_select_docs_refuses_an_unlistable_linked_directory_a_dotdot_pattern_reaches_through_the_link(tmp_path: Path):
    root = _alias_through_a_link(tmp_path)
    with unlistable(tmp_path / "outside"), pytest.raises(DocSelectionError, match=r"cannot list .*link"):
        select_docs(root, {"include": ["../root/link/*.md"]})


def test_select_docs_does_not_refuse_an_unlistable_directory_a_dotdot_pattern_lists_beside_the_root(tmp_path: Path):
    root = _alias_through_a_link(tmp_path)
    assert _names(root, ["docs/*.md", "../outside/*.md"]) == ["alias.md", "top.md"]
    with unlistable(tmp_path / "outside"):
        assert _names(root, ["docs/*.md", "../outside/*.md"]) == ["top.md"]


@pytest.mark.parametrize("pattern", ["link/**/*.md", "link/*/*.md"])
def test_select_docs_refuses_an_unlistable_directory_below_a_linked_directory_outside_the_root(tmp_path: Path, pattern: str):
    root = _alias_through_a_link(tmp_path)
    sub = tmp_path / "outside/sub"
    sub.mkdir()
    (sub / "deep.md").symlink_to(root / "docs/top.md")
    assert "deep.md" in _names(root, [pattern])
    with unlistable(sub), pytest.raises(DocSelectionError, match=r"cannot list .*link/sub: \S") as caught:
        select_docs(root, {"include": [pattern], "min_docs": 1})
    assert "min_docs" not in str(caught.value)


def test_select_docs_lists_each_directory_a_repeated_double_star_reaches_once_per_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "root"
    deep = root / "a/b/c/d/e/f"
    deep.mkdir(parents=True)
    (deep / "x.md").write_text("x", encoding="utf-8")
    listed: list[str] = []
    real_scan = spec._scan

    def counting(directory):
        listed.append(str(directory))
        return real_scan(directory)

    monkeypatch.setattr(spec, "_scan", counting)
    assert _names(root, ["**/**/*.md"]) == ["x.md"]
    assert len(listed) == 3 * 7  # the root and six directories, each for ``**/**/*.md``, ``**/*.md`` and ``*.md``
