# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1383: ``select_docs`` raises for a directory its include pattern has to list and cannot, where ``Path.glob`` left
the directory out and the smaller set was counted against ``min_docs``. The directories have mode 111."""

from __future__ import annotations

from pathlib import Path

import pytest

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
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match="docs/sub"):
        select_docs(root, {"include": ["docs/*/a.md"]})


def test_select_docs_ignores_an_unlistable_directory_the_exclude_list_drops(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/**/*.md"], ["docs/sub/**"]) == ["top.md"]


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
    with unlistable(outside):
        assert _names(root, ["docs/**/*.md", "link/*.md"]) == ["a.md", "top.md", "x.md"]
