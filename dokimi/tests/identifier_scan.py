# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One ``repo scan --fail-on fail`` of a small tree with ``identifiers = "fail"``: its exit code and its identifier claims."""

from __future__ import annotations

import json
from pathlib import Path

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
FILES = {
    MANIFEST: "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n",
    ".github/dokimi/scan.toml": 'identifiers = "fail"\n',
}


def scan_claims(root: Path, capsys, files: dict[str, str], *extra: str) -> tuple[int, list[tuple[str, str, str]]]:
    """The exit code, and each identifier claim as ``(claim, status, why)`` in report order, of ``files`` written under ``root``."""
    for rel, text in {**FILES, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--fail-on", "fail", "--json", *extra])
    code = 0
    try:
        args.func(args)
    except SystemExit as stop:
        code = int(stop.code or 0)
    claims = json.loads(capsys.readouterr().out)["data"]["claims"]
    return code, [(c["claim"], c["status"], c["why"]) for c in claims if c["kind"] == "identifier"]
