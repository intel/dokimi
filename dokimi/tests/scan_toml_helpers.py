# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Helpers of the tests that run ``repo scan --json`` on a tree written to ``tmp_path``, with a ``.dokimi/scan.toml``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.cli import build_parser


def write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def scan(capsys, root: Path, scan_toml: str | None, *flags: str) -> tuple[int, dict[str, Any]]:
    """``(exit code, JSON document)`` of ``repo scan`` on ``root`` once ``scan_toml`` is written to ``.dokimi/scan.toml``."""
    if scan_toml is not None:
        write_tree(root, {".dokimi/scan.toml": scan_toml})
    args = build_parser().parse_args(["repo", "scan", str(root), *flags, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def by_claim(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["claim"]: c for c in data["claims"]}
