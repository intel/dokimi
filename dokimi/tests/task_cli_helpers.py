# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A minimal Harbor task on disk and an in-process ``dokimi`` call that returns its ``cli_output.v1`` document."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi import cli


def _harbor(root: Path, name: str = "hb-task") -> Path:
    task = root / name
    for sub in ("environment", "solution", "tests"):
        (task / sub).mkdir(parents=True)
    (task / "instruction.md").write_text("Fix it.", encoding="utf-8")
    (task / "task.toml").write_text(
        '[metadata]\ntags = ["onedal"]\n\n[environment]\nworkdir = "/app"\n', encoding="utf-8"
    )
    return task


def _cli(monkeypatch, capsys, *argv: str) -> tuple[int, dict[str, Any]]:
    """Run the CLI; return its exit code and the one cli_output.v1 document it printed on stdout."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:  # a message exits 1, as the shell sees it
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    out = capsys.readouterr().out
    return code, json.loads(out)
