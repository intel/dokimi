# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1489: an ignored claim is counted apart (`ignored`, a subset of `unresolved`) in every scan count.

The counts come from ``dokimi.repos.l0``, the console line from ``dokimi.commands.repo_scan`` and the
``--json`` summary from ``dokimi.commands.repo``; ``dokimi.report.summary`` renders the cell.
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.artifacts import schema_errors
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: ignored-repro
source: {url: https://github.com/example/ignored-repro}
guidance:
  globs: ["**/AGENTS.md"]
"""
NOTES = "### Notes\n\n- `sibling_pkg` is a sibling package.\n- `old_helper` parses the config.\n"
IGNORE = '[[ignore]]\npattern = "sibling_*"\nkind = "identifier"\nreason = "sibling packages in other repositories"\n'


def _repo(root: Path, scan_toml: str | None) -> Path:
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": NOTES}
    if scan_toml is not None:
        files[".dokimi/scan.toml"] = scan_toml
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"),
                                      *flags])
    args.func(args)
    return capsys.readouterr().out


def test_an_ignored_claim_is_counted_apart_in_every_block_and_in_the_json_summary(tmp_path, capsys):
    root = _repo(tmp_path, IGNORE)
    doc = json.loads(_scan(root, capsys, "--json"))
    data = doc["data"]
    assert [c["status"] for c in data["claims"] if c["claim"] == "sibling_pkg"] == ["unresolved_ignored"]
    assert data["counts"]["unresolved"] == 2 and data["counts"]["ignored"] == 1
    assert data["counts"]["ok"] + data["counts"]["unresolved"] + data["counts"]["fail"] == data["counts"]["total"]
    assert data["by_file"]["AGENTS.md"]["ignored"] == 1
    assert data["by_kind"]["identifier"]["ignored"] == 1
    assert data["by_source"]["framework"]["ignored"] == 1
    assert doc["summary"]["claims"]["ignored"] == 1 and doc["summary"]["claims"]["unresolved"] == 2
    assert schema_errors("repo_readiness.v1", data) == []


def test_a_repository_with_no_ignore_entry_has_no_ignored_key(tmp_path, capsys):
    root = _repo(tmp_path, None)
    doc = json.loads(_scan(root, capsys, "--json"))
    assert doc["data"]["counts"]["unresolved"] == 2
    assert "ignored" not in doc["data"]["counts"] and "ignored" not in doc["summary"]["claims"]
    assert "claims: 2 (ok 0, unresolved 2, fail 0)" in _scan(root, capsys)


def test_a_v1_document_with_ignored_zero_still_validates(tmp_path, capsys):
    data = json.loads(_scan(_repo(tmp_path, None), capsys, "--json"))["data"]
    data["counts"]["ignored"] = 0
    assert schema_errors("repo_readiness.v1", data) == []


def test_the_console_line_shows_the_ignored_count_inside_unresolved(tmp_path, capsys):
    out = _scan(_repo(tmp_path, IGNORE), capsys)
    assert "claims: 2 (ok 0, unresolved 2 (1 ignored), fail 0)" in out


def test_report_summary_shows_the_ignored_cell_after_unresolved(tmp_path, capsys):
    root = _repo(tmp_path / "repo", IGNORE)
    scan = tmp_path / "scan.json"
    scan.write_text(_scan(root, capsys, "--json"), encoding="utf-8")
    md = render(summarize([str(scan)]), "markdown")
    assert "claims.unresolved 2" in md and "claims.ignored 1" in md
