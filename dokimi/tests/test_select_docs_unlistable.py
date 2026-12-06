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


def test_select_docs_looks_up_a_literal_last_name_in_a_directory_it_cannot_list(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/*/a.md"]) == ["a.md"]
        with pytest.raises(DocSelectionError, match="docs/sub"):
            select_docs(root, {"include": ["docs/sub/*.md"]})


def test_select_docs_ignores_an_unlistable_directory_the_exclude_list_drops(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/**/*.md"], ["docs/sub/**"]) == ["top.md"]
        assert _names(root, ["docs/**/*.md"], ["docs/sub"]) == ["top.md"]


def test_select_docs_refuses_a_directory_the_exclude_list_drops_without_the_files_below_it(tmp_path: Path):
    root = _docs(tmp_path)
    assert _names(root, ["docs/**/*.md"], ["docs/[s]ub"]) == ["a.md", "top.md", "x.md"]
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/[s]ub"]})


def test_select_docs_refuses_a_directory_an_exclude_of_one_file_name_below_it_leaves_documents_in(tmp_path: Path):
    root = _docs(tmp_path)
    assert _names(root, ["docs/**/*.md"], ["docs/*/x"]) == ["a.md", "top.md", "x.md"]
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/*/x"]})


def test_select_docs_ignores_an_unlistable_directory_a_trailing_wildcard_exclude_drops(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/**/*.md"], ["docs/s*"]) == ["top.md"]


def test_select_docs_ignores_an_unlistable_directory_an_exclude_of_everything_in_it_drops(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/**/*.md"], ["docs/sub/*"]) == ["top.md"]
        assert _names(root, ["docs/**/*.md"], ["docs/*/*"]) == ["top.md"]
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/sub/a*"]})


def test_select_docs_refuses_a_directory_only_a_non_wildcard_form_of_an_exclude_matches(tmp_path: Path):
    root = _docs(tmp_path)
    assert _names(root, ["docs/**/*.md"], ["docs/sub?/**"]) == ["a.md", "top.md", "x.md"]
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/sub?/**"]})


def test_select_docs_ignores_an_unlistable_directory_whose_every_selectable_document_an_exclude_drops(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    include = ["README.md", "docs/**/*.md"]
    with unlistable(root / "docs/sub"):
        assert _names(root, include, ["docs/*.md"]) == ["README.md"]
        assert _names(root, ["docs/sub/*.md"], ["docs/*.md"]) == []
        for exclude in (["docs/*.txt"], ["docs/a*.md"], ["docs/?.md"], ["docs/sub/?*.md"], ["docs/sub/a.md"], ["docs/sub/*/*.md"]):
            with pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
                select_docs(root, {"include": include, "exclude": exclude})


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


def test_select_docs_does_not_list_a_directory_a_dotdot_pattern_leaves_the_root_for(tmp_path: Path):
    root = _docs(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    with unlistable(outside):
        assert _names(root, ["docs/**/*.md", "../outside/**/*.md"]) == ["a.md", "top.md", "x.md"]


def test_select_docs_does_not_list_the_directory_an_exclude_drops_where_a_literal_path_starts(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/top.md", "docs/sub/**/*.md"], ["docs/sub/**"]) == ["top.md"]


def test_select_docs_ignores_an_unlistable_directory_below_one_the_exclude_list_names(tmp_path: Path):
    root = _docs(tmp_path)
    _link(root / "alias", root / "docs/sub/deep")
    with unlistable(root / "docs/sub/deep"):
        assert _names(root, ["alias/*.md"], ["docs/sub"]) == []
        with pytest.raises(DocSelectionError, match=r"cannot list .*/root/alias"):
            select_docs(root, {"include": ["alias/*.md"], "exclude": ["docs/other"]})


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


def test_select_docs_leaves_out_a_link_whose_target_cannot_be_reached(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "shared/locked/inner").mkdir(parents=True)
    _link(root / "docs/alias", root / "shared/locked/inner")
    with unlistable(root / "shared/locked", 0o000):
        assert _names(root, ["docs/*/*.md"]) == ["a.md"]


def test_select_docs_ignores_an_unlistable_directory_a_wildcard_with_a_question_mark_exclude_drops(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"):
        assert _names(root, ["docs/**/*.md"], ["docs/su?/*"]) == ["top.md"]


def test_select_docs_walks_on_through_a_dotdot_that_comes_back_into_the_root(tmp_path: Path):
    root = _docs(tmp_path)
    with unlistable(root / "docs/sub"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub"):
        select_docs(root, {"include": ["../root/docs/**/*.md"], "min_docs": 1})


def test_select_docs_does_not_list_a_directory_outside_the_root_after_a_dotdot_that_comes_back(tmp_path: Path):
    root = _docs(tmp_path)
    (tmp_path / "outside").mkdir()
    with unlistable(tmp_path / "outside"):
        assert _names(root, ["../root/docs/top.md", "../outside/*.md"]) == ["top.md"]


def test_select_docs_does_not_list_the_root_an_exclude_drops_every_wildcard_match_of(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    with unlistable(root):
        assert _names(root, ["README.md", "*.txt"], ["*.txt"]) == ["README.md"]
        assert _names(root, ["README.md", "d*/*.md"], ["d*/*.md"]) == ["README.md"]
    with unlistable(root), pytest.raises(DocSelectionError, match=r"cannot list .*root"):
        select_docs(root, {"include": ["README.md", "*.txt"], "exclude": ["*.md"]})


def test_select_docs_lists_the_directory_a_literal_link_in_an_excluded_one_leads_to(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "shared/locked").mkdir(parents=True)
    (root / "shared/locked/a.md").write_text("a", encoding="utf-8")
    _link(root / "docs/sub/alias", root / "shared/locked")
    include, exclude = ["docs/top.md", "docs/sub/alias/*.md"], ["docs/sub/**"]
    assert _names(root, include, exclude) == ["a.md", "top.md"]
    with unlistable(root / "shared/locked"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub/alias"):
        select_docs(root, {"include": include, "exclude": exclude, "min_docs": 1})


def test_select_docs_reads_a_bracket_class_that_starts_with_a_closing_bracket_as_fnmatch_does(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    include = ["README.md", "docs/[]x]*.md"]
    (root / "docs/x.md").write_text("x", encoding="utf-8")
    assert _names(root, include, ["docs/*x]*.md"]) == ["README.md", "x.md"]
    with unlistable(root / "docs"), pytest.raises(DocSelectionError, match=r"cannot list .*docs"):
        select_docs(root, {"include": include, "exclude": ["docs/*x]*.md"], "min_docs": 1})


def test_select_docs_lists_a_directory_a_link_below_an_excluded_one_leads_to(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    (root / "shared/locked").mkdir(parents=True)
    (root / "shared/locked/a.md").write_text("a", encoding="utf-8")
    _link(root / "docs/sub/alias", root / "shared/locked")
    include = ["README.md", "docs/*/alias/*.md"]
    assert _names(root, include, ["docs/*.md"]) == ["README.md", "a.md"]
    with unlistable(root / "shared/locked"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub/alias"):
        select_docs(root, {"include": include, "exclude": ["docs/*.md"], "min_docs": 1})
    include = ["README.md", "docs/*/*/*.md"]
    with unlistable(root / "shared/locked"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/sub/alias"):
        select_docs(root, {"include": include, "exclude": ["docs/sub/**"], "min_docs": 1})


def test_select_docs_lists_a_directory_a_dotdot_after_an_excluded_wildcard_branch_leads_to(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    (root / "shared").mkdir()
    (root / "shared/a.md").write_text("a", encoding="utf-8")
    include = ["README.md", "docs/*/../../shared/*.md"]
    assert _names(root, include, ["docs/**"]) == ["README.md", "a.md"]
    with unlistable(root / "shared"), pytest.raises(DocSelectionError, match=r"cannot list .*shared"):
        select_docs(root, {"include": include, "exclude": ["docs/**"], "min_docs": 1})


def test_select_docs_lists_the_target_of_a_link_that_stays_inside_an_excluded_directory(tmp_path: Path):
    root = _docs(tmp_path)
    (root / "README.md").write_text("readme", encoding="utf-8")
    (root / "docs/real").mkdir()
    (root / "docs/real/x.md").write_text("x", encoding="utf-8")
    _link(root / "docs/alias", root / "docs/real")
    include, exclude = ["README.md", "docs/a*/*.md"], ["docs/a*/*.md"]
    assert _names(root, include, exclude) == ["README.md", "x.md"]
    with unlistable(root / "docs/real"), pytest.raises(DocSelectionError, match=r"cannot list .*docs/alias"):
        select_docs(root, {"include": include, "exclude": exclude, "min_docs": 1})


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
