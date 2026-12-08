# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1715: an `ok_basename` and an `ok_suffix` claim are counted apart (`basename`, `suffix`, subsets of `ok`).

The counts come from ``dokimi.repos.l0``, the console line from ``dokimi.commands._shared`` and the
``--json`` summary from ``dokimi.commands.repo``; ``dokimi.report.summary`` renders the cell and the list.
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.artifacts import schema_errors
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: bare-repro
source: {url: https://github.com/example/bare-repro}
guidance:
  globs: ["**/AGENTS.md"]
"""
ROOT_ONLY = "# Notes\n\n- Build with `scripts/build.sh`.\n"
BARE = ROOT_ONLY + "- Test with `test.sh`.\n"
BOTH = BARE + "- Run `pkg/run.sh`.\n"


def _repo(root: Path, notes: str) -> Path:
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": notes, "scripts/build.sh": "echo hi\n",
             "scripts/test.sh": "echo test\n", "sub/pkg/run.sh": "echo run\n"}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"),
                                      *flags])
    args.func(args)
    return capsys.readouterr().out


def test_a_bare_name_is_counted_apart_in_every_block_and_in_the_json_summary(tmp_path, capsys):
    doc = json.loads(_scan(_repo(tmp_path, BARE), capsys, "--json"))
    data = doc["data"]
    assert {c["claim"]: c["status"] for c in data["claims"]} == {"scripts/build.sh": "ok", "test.sh": "ok_basename"}
    assert data["counts"] == {"ok": 2, "unresolved": 0, "fail": 0, "total": 2, "basename": 1}
    assert data["by_file"]["AGENTS.md"]["basename"] == 1
    assert data["by_kind"]["path"]["basename"] == 1
    assert data["by_source"]["framework"]["basename"] == 1
    assert doc["summary"]["claims"]["basename"] == 1 and doc["summary"]["claims"]["ok"] == 2
    assert schema_errors("repo_readiness.v1", data) == []


def test_a_path_found_only_below_another_directory_is_counted_as_suffix(tmp_path, capsys):
    data = json.loads(_scan(_repo(tmp_path, BOTH), capsys, "--json"))["data"]
    assert [c["status"] for c in data["claims"] if c["claim"] == "pkg/run.sh"] == ["ok_suffix"]
    assert data["counts"]["suffix"] == 1 and data["counts"]["basename"] == 1 and data["counts"]["ok"] == 3
    assert data["by_file"]["AGENTS.md"]["suffix"] == 1


def test_a_repository_that_names_every_path_from_the_root_has_neither_key(tmp_path, capsys):
    doc = json.loads(_scan(_repo(tmp_path, ROOT_ONLY), capsys, "--json"))
    assert doc["data"]["counts"] == {"ok": 1, "unresolved": 0, "fail": 0, "total": 1}
    assert "basename" not in doc["summary"]["claims"] and "suffix" not in doc["summary"]["claims"]
    assert "claims: 1 (ok 1, unresolved 0, fail 0)" in _scan(tmp_path, capsys)


def test_a_v1_document_with_basename_and_suffix_zero_still_validates(tmp_path, capsys):
    data = json.loads(_scan(_repo(tmp_path, ROOT_ONLY), capsys, "--json"))["data"]
    data["counts"].update(basename=0, suffix=0)
    assert schema_errors("repo_readiness.v1", data) == []


def test_the_console_line_names_each_count_inside_ok(tmp_path, capsys):
    assert "claims: 2 (ok 2 (1 by bare name), unresolved 0, fail 0)" in _scan(_repo(tmp_path / "a", BARE), capsys)
    assert "claims: 3 (ok 3 (1 by bare name, 1 by suffix), unresolved 0, fail 0)" in _scan(
        _repo(tmp_path / "b", BOTH), capsys)


def test_the_console_line_names_suffix_alone(tmp_path, capsys):
    notes = ROOT_ONLY + "- Run `pkg/run.sh`.\n"
    assert "claims: 2 (ok 2 (1 by suffix), unresolved 0, fail 0)" in _scan(_repo(tmp_path, notes), capsys)


def test_report_summary_shows_the_cell_and_lists_the_claims_in_a_details_block(tmp_path, capsys):
    scan = tmp_path / "scan.json"
    scan.write_text(_scan(_repo(tmp_path / "repo", BOTH), capsys, "--json"), encoding="utf-8")
    summary = summarize([str(scan)])
    md = render(summary, "markdown")
    assert "claims.ok 3" in md and "claims.basename 1" in md and "claims.suffix 1" in md
    assert "<details>" in md and md.rstrip().endswith("</details>")
    block = md.split("<details>")[1]
    assert "| AGENTS.md | 4 | `test.sh` | ok_basename | `scripts/test.sh` |" in block
    assert "| AGENTS.md | 5 | `pkg/run.sh` | ok_suffix | `sub/pkg/run.sh` |" in block
    assert "scripts/build.sh" not in block
    assert [n["status"] for n in summary["checks"][0]["by_name"]] == ["ok_basename", "ok_suffix"]
    assert schema_errors("report_summary.v1", summary) == []


def test_report_summary_has_no_details_block_without_such_claims(tmp_path, capsys):
    scan = tmp_path / "scan.json"
    scan.write_text(_scan(_repo(tmp_path / "repo", ROOT_ONLY), capsys, "--json"), encoding="utf-8")
    summary = summarize([str(scan)])
    assert "<details>" not in render(summary, "markdown")
    assert "by_name" not in summary["checks"][0]
