# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`data import docling` writes a lone surrogate of the converted Markdown as ``?`` (#1653).

The encoding rule of AGENTS.md: ``"replace"`` for written text, ``"strict"`` where the raise is the guard.
``write_text_atomic`` takes the handler as ``errors=`` and keeps the strict default for its other callers.
"""

from __future__ import annotations

import pytest

from dokimi.artifacts import load_artifact
from dokimi.atomic_write import write_text_atomic
from dokimi.cli import build_parser
from dokimi.ingest import docling_loader
from dokimi.ingest.docling_loader import SOURCES_NAME
from tests.cli_refusal import refusal


def test_data_import_docling_writes_a_lone_surrogate_of_the_markdown_as_a_question_mark(tmp_path, monkeypatch):
    """The issue's repro: exit 5 and a UnicodeEncodeError traceback from `write_text_atomic` on main."""
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.pdf").write_bytes(b"%PDF-1.4\n")
    (tmp_path / "in" / "b.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(docling_loader, "docling_available", lambda: True)
    monkeypatch.setattr(docling_loader, "convert_to_markdown",
                        lambda path: "a \ud800 b" if path.stem == "a" else "# plain\n")
    args = build_parser().parse_args(["data", "import", "docling", "--input", str(tmp_path / "in"),
                                      "--out-dir", str(tmp_path / "out")])
    with refusal() as exit_info:
        args.func(args)
    assert exit_info.code == 0
    assert (tmp_path / "out" / "a-pdf.md").read_text(encoding="utf-8") == "a ? b"
    assert (tmp_path / "out" / "b-pdf.md").read_text(encoding="utf-8") == "# plain\n"  # a text that encodes is written as it was
    record = load_artifact("docling_sources", tmp_path / "out" / SOURCES_NAME)
    assert record["files"] == [{"name": "a-pdf.md", "source": "../in/a.pdf"},
                               {"name": "b-pdf.md", "source": "../in/b.pdf"}]
    assert "Materialized 2 Markdown file(s)" in exit_info.out


def test_write_text_atomic_writes_a_lone_surrogate_as_a_question_mark_with_errors_replace(tmp_path):
    write_text_atomic(tmp_path / "x.md", "a \ud800 b \udcff", errors="replace")
    assert (tmp_path / "x.md").read_bytes() == b"a ? b ?"


def test_write_text_atomic_still_raises_on_a_lone_surrogate_by_default_and_keeps_the_file(tmp_path):
    """The default is open's: a caller that names no handler keeps its guard, and nothing is left half-written."""
    target = tmp_path / "x.md"
    target.write_text("old", encoding="utf-8")
    with pytest.raises(UnicodeEncodeError):
        write_text_atomic(target, "a \ud800 b")
    with pytest.raises(UnicodeEncodeError):
        write_text_atomic(target, "a \ud800 b", errors="strict")
    assert target.read_text(encoding="utf-8") == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.md"]  # no tmp file
