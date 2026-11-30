# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval personas validate` rejects a persona file it cannot validate with a message, not a traceback."""

from __future__ import annotations

import json
import os

import pytest

from dokimi import cli

_PERSONA = {"id": "p1", "name": "Ana", "skill_level": "novice"}


def _approve(path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "personas", "validate", "--file", str(path)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def test_approve_accepts_a_valid_persona_file(tmp_path, monkeypatch, capsys):
    f = tmp_path / "personas.json"
    f.write_text(json.dumps({"product": "oneTBB", "personas": [_PERSONA]}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "personas", "validate", "--file", str(f)])
    cli.main()
    assert "Validated 1 personas" in capsys.readouterr().out


@pytest.mark.parametrize(
    "content",
    [
        b"[1, 2]",
        b'{"product": "p", "personas": 3}',
        b'{"product": "p", "personas": ["not-an-object"]}',
        b"\xff\xfe\x00",
    ],
    ids=["not-an-object", "personas-not-a-list", "persona-not-an-object", "not-utf8"],
)
def test_approve_exits_2_with_a_message_on_an_invalid_file(tmp_path, monkeypatch, capsys, content):
    f = tmp_path / "personas.json"
    f.write_bytes(content)
    assert _approve(f, monkeypatch) == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "Traceback" not in err
    if content.startswith(b"\xff"):
        assert f"Error: --file {f}: 'utf-8' codec can't decode" in err
    if content.endswith(b'["not-an-object"]}'):
        assert "'not-an-object'" in err


def test_approve_exits_2_when_the_path_is_a_directory(tmp_path, monkeypatch, capsys):
    assert _approve(tmp_path, monkeypatch) == 2
    assert f"Error: --file {tmp_path}: Is a directory" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads under a mode 000 directory")
def test_approve_exits_2_naming_the_flag_on_a_file_it_cannot_reach(tmp_path, monkeypatch, capsys):
    locked = tmp_path / "locked"
    locked.mkdir()
    f = locked / "personas.json"
    f.write_text("{}", encoding="utf-8")
    locked.chmod(0)
    try:
        assert _approve(f, monkeypatch) == 2
    finally:
        locked.chmod(0o755)
    assert capsys.readouterr().err.strip() == f"Error: --file {f}: Permission denied"


def test_approve_exits_2_naming_the_flag_on_a_missing_file(tmp_path, monkeypatch, capsys):
    f = tmp_path / "missing.json"
    assert _approve(f, monkeypatch) == 2
    assert capsys.readouterr().err.strip() == f"Error: --file {f}: No such file or directory"
