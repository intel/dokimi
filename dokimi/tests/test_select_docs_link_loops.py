# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1383: a link that loops, or that ``resolve`` cannot follow, leads nowhere: ``select_docs`` does not take it for an
unlistable directory its pattern walks, and the ``min_docs`` error comes out as before. The helper is called itself
for the ``resolve`` failure, as ``_outside_links`` on this base does not guard it."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.runner.spec import DocSelectionError, _refuse_unlistable, select_docs


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")


def _failing_resolve(monkeypatch: pytest.MonkeyPatch, name: str, exc: Exception) -> None:
    real = Path.resolve

    def resolve(self: Path, *args, **kwargs):
        if self.name == name:
            raise exc
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)


@pytest.mark.parametrize("exc", [RuntimeError("Symlink loop from 'docs'"), OSError(40, "Too many levels of links")])
def test_the_unlistable_check_walks_nothing_under_a_docs_link_resolve_cannot_follow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
):
    _link(tmp_path / "docs", tmp_path / "docs")
    _failing_resolve(monkeypatch, "docs", exc)
    _refuse_unlistable(tmp_path, "docs/**/*.md", [])


def test_select_docs_min_docs_error_on_a_loop_below_the_pattern_base_is_a_selection_error(tmp_path: Path):
    (tmp_path / "docs").mkdir()
    _link(tmp_path / "docs" / "sub", tmp_path / "docs" / "sub")
    with pytest.raises(DocSelectionError, match="fewer than min_docs=1"):
        select_docs(tmp_path, {"include": ["docs/**/*.md"], "min_docs": 1})


def test_select_docs_keeps_the_documents_beside_a_loop_below_the_pattern_base(tmp_path: Path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("a", encoding="utf-8")
    _link(tmp_path / "docs" / "sub", tmp_path / "docs" / "sub")
    assert [p.name for p in select_docs(tmp_path, {"include": ["docs/**/*.md"], "min_docs": 1})] == ["a.md"]
