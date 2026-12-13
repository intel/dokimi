# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`data import docling`: an unusable --input or --out-dir exits 2 with a message, not a traceback."""

from __future__ import annotations

import pytest

import os
import sys

from dokimi.cli import build_parser
from dokimi.ingest import docling_loader


from tests.cli_refusal import refusal

@pytest.fixture
def fake_docling(monkeypatch):
    monkeypatch.setattr(docling_loader, "docling_available", lambda: True)
    monkeypatch.setattr(docling_loader, "convert_to_markdown", lambda path: f"# {path.stem}\n")


def _ingest(src, out_dir):
    args = build_parser().parse_args(
        ["data", "import", "docling", "--input", str(src), "--out-dir", str(out_dir)])
    args.func(args)


def test_an_out_dir_that_is_a_file_exits_2_with_its_path(tmp_path, capsys, fake_docling):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    out = tmp_path / "out"
    out.write_text("not a directory")
    with refusal() as exc:
        _ingest(src, out)
    assert exc.code == 2
    assert f"Error: ingest into {out} failed" in exc.err


def test_an_os_error_while_converting_exits_2_with_the_reason(tmp_path, capsys, monkeypatch):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    monkeypatch.setattr(docling_loader, "docling_available", lambda: True)

    def unreadable(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(docling_loader, "convert_to_markdown", unreadable)
    with refusal() as exc:
        _ingest(src, tmp_path / "out")
    assert exc.code == 2
    assert "Permission denied" in exc.err


def test_a_usable_out_dir_still_gets_the_markdown(tmp_path, capsys, fake_docling):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    out = tmp_path / "out"
    _ingest(src, out)
    assert (out / "a-pdf.md").read_text(encoding="utf-8") == "# a\n"
    assert "Materialized 1 Markdown file(s)" in capsys.readouterr().out


@pytest.mark.parametrize("make, reason", [
    (lambda p: None, "no such file or directory"),
    (lambda p: p.symlink_to(p.parent / "gone"), "no such file or directory"),
    (lambda p: p.mkdir(), "no supported documents"),
    (lambda p: p.write_text("x"), "no supported documents"),
], ids=["missing", "dangling-link", "empty-directory", "unsupported-file"])
def test_a_bad_input_exits_2_before_the_docling_check(tmp_path, make, reason, monkeypatch):
    """The input is refused the same way with or without the ocr extra: before the install hint."""
    monkeypatch.setattr(docling_loader, "docling_available", lambda: False)
    src = tmp_path / "in"
    make(src)
    with refusal() as exc:
        _ingest(src, tmp_path / "out")
    assert exc.code == 2
    assert f"--input {src}: {reason}" in exc.err


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
def test_an_unreadable_input_exits_2(tmp_path, fake_docling):
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.pdf").write_text("x")
    src.chmod(0)
    try:
        with refusal() as exc:
            _ingest(src, tmp_path / "out")
    finally:
        src.chmod(0o700)
    assert exc.code == 2
    assert f"--input {src}: permission denied" in exc.err


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
def test_an_input_under_a_parent_that_cannot_be_searched_exits_2(tmp_path, fake_docling):
    """Review of #1899: `Path.exists()` raises there on Python 3.13 (a traceback, exit 5) and says "missing" on 3.14."""
    locked = tmp_path / "locked"
    locked.mkdir()
    src = locked / "a.pdf"
    src.write_text("x")
    locked.chmod(0)
    try:
        with refusal() as exc:
            _ingest(src, tmp_path / "out")
    finally:
        locked.chmod(0o700)
    assert exc.code == 2
    assert f"--input {src}: permission denied" in exc.err
