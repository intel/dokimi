# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""scripts/check_encoding_errors.py: a UTF-8 encode or text write with no ``errors=`` fails, with its line (#1619)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_encoding_errors as cee  # noqa: E402

FLAGGED = [
    "text.encode()",
    'text.encode("utf-8")',
    'text.encode("utf8")',
    'text.encode("UTF-8")',
    "text.encode('utf_8')",
    'text.encode(encoding="utf-8")',
    'path.write_text(text, encoding="utf-8")',
    'path.write_text(text, "utf-8")',
    'open(path, "w", encoding="utf-8")',
    'open(path, mode="a", encoding="utf-8")',
    'open(path, "x", encoding="utf-8")',
    'open(path, "r+", encoding="utf-8")',
    'io.open(path, "w", encoding="utf-8")',
    'path.open("w", encoding="utf-8")',
    'path.open(mode="w+", encoding="utf-8")',
    'open(path, "w", -1, "utf-8")',
    'path.open("w", -1, "utf-8")',
    'text.encode("utf-8", **{})',
    'path.write_text(text, encoding="utf-8", **{"newline": "\\n"})',
    'path.write_text(text, *("utf-8",))',
    'open(path, *["w"], encoding="utf-8")',
    'path.write_text(text, encoding="utf-8", errors=None)',
    'path.write_text(text, "utf-8", None)',
    'open(path, "w", encoding="utf-8", errors=None)',
    'path.open("w", -1, "utf-8", None)',
    'path.open("w", encoding="utf-8", errors=None)',
]

PASSING = [
    'text.encode("utf-8", errors="replace")',
    'text.encode("utf-8", "surrogatepass")',
    'text.encode(errors="strict")',
    'text.encode(encoding="utf-8", errors="strict")',
    'text.encode("ascii")',
    'text.encode("latin-1")',
    'path.write_text(text, encoding="utf-8", errors="replace")',
    'path.write_text(text, "utf-8", "replace")',
    'path.write_text(text, encoding="ascii")',
    'path.write_text(text)',
    'open(path, "w", encoding="utf-8", errors="strict")',
    'open(path, "a", -1, "utf-8", "replace")',
    'path.open("w", encoding="utf-8", errors="replace")',
    'path.open("w", -1, "utf-8", "replace")',
    'open(path, encoding="utf-8")',
    'open(path, "r", encoding="utf-8")',
    'path.open("rb")',
    'open(path, "wb")',
    'path.open(encoding="utf-8")',
    'open(path, "w", encoding="latin-1")',
    'text.encode("utf-8", **{"errors": "replace"})',
    'path.write_text(text, "utf-8", *("replace",))',
    'text.encode("utf-8", **options)',
    'text.encode(*args)',
    'text.encode("utf-8", **{**options})',
]


def _check(tmp_path: Path, call: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str]]:
    source = tmp_path / "module.py"
    source.write_text(f"x = 1\nvalue = {call}\n", encoding="utf-8")
    code = cee.main([str(source)])
    return code, capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("call", FLAGGED)
def test_a_utf8_encode_or_write_with_no_errors_is_flagged_with_its_line(tmp_path, capsys, call):
    code, lines = _check(tmp_path, call, capsys)
    assert code == 1
    shown = cee._shown(tmp_path / "module.py")  # as_posix: forward slashes on Windows too
    assert lines[0] == f"{shown}:2: {ast.unparse(ast.parse(call, mode='eval').body)}"
    assert "1 encode or write without errors=" in lines[-1]


@pytest.mark.parametrize("call", PASSING)
def test_a_call_that_names_its_handler_or_is_not_a_utf8_write_passes(tmp_path, capsys, call):
    code, lines = _check(tmp_path, call, capsys)
    assert (code, lines) == (0, [])


def test_the_closing_line_says_which_handler_fits_which_use(tmp_path, capsys):
    _, lines = _check(tmp_path, 'text.encode("utf-8")', capsys)
    assert 'errors="surrogatepass"' in lines[-1] and "hash" in lines[-1]
    assert 'errors="replace"' in lines[-1] and "written or sent" in lines[-1]
    assert 'errors="strict"' in lines[-1] and "guard" in lines[-1]


def test_every_finding_of_a_file_is_listed_in_line_order(tmp_path, capsys):
    source = tmp_path / "module.py"
    source.write_text('b = "x".encode()\n\n\npath.write_text(b, encoding="utf-8")\n', encoding="utf-8")
    assert cee.main([str(source)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.rsplit(":", 2)[1] for line in lines[:-1]] == ["1", "4"]  # a drive prefix `C:` holds a colon too
    assert "2 encode or write without errors=" in lines[-1]


def test_a_directory_is_walked_for_python_files(tmp_path, capsys):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text('x = "a".encode()\n', encoding="utf-8")
    (tmp_path / "pkg" / "notes.txt").write_text('x = "a".encode()\n', encoding="utf-8")
    assert cee.main([str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines()[0].endswith("a.py:1: 'a'.encode()")


def test_with_no_path_the_package_is_scanned(tmp_path, monkeypatch, capsys):
    (tmp_path / "bad.py").write_text('x = "a".encode()\n', encoding="utf-8")
    monkeypatch.setattr(cee, "PACKAGE", tmp_path)
    assert cee.main([]) == 1
    assert "bad.py:1:" in capsys.readouterr().out


def test_the_package_at_head_names_the_error_handler_of_every_utf8_encode_and_write(capsys):
    code = cee.main([])
    assert (code, capsys.readouterr().out) == (0, "")
