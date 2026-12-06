# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`tools preference --items-out`: a path that cannot be written exits 2 with a message."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.cli import main

GROUPS = Path(__file__).resolve().parent / "fixtures" / "tool_preference" / "groups.json"


def _preference(monkeypatch, items_out: Path) -> None:
    monkeypatch.setattr("sys.argv", [
        "dokimi", "tools", "preference", "--groups", str(GROUPS), "--dry-run", "--items-out", str(items_out),
    ])
    main()


def test_an_items_out_inside_a_regular_file_exits_2_naming_the_path(tmp_path, capsys, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "items.json"
    with pytest.raises(SystemExit) as exc:
        _preference(monkeypatch, target)
    assert exc.value.code == 2
    assert f"Error: cannot write --items-out {target}" in capsys.readouterr().err


def test_an_items_out_that_is_a_directory_exits_2_naming_the_path(tmp_path, capsys, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        _preference(monkeypatch, tmp_path)
    assert exc.value.code == 2
    assert f"Error: cannot write --items-out {tmp_path}" in capsys.readouterr().err


def test_a_writable_items_out_still_gets_the_items(tmp_path, capsys, monkeypatch):
    out = tmp_path / "items.json"
    _preference(monkeypatch, out)
    assert out.read_text(encoding="utf-8").startswith("[")
    assert f"items -> {out}" in capsys.readouterr().out
