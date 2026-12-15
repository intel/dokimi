# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1755: under `repo scan --fail-on fail` a failed claim the gate counts is an `error` finding at its file and line."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.cli import build_parser
from dokimi.commands.repo import cmd_repo_scan
from dokimi.commands.repo_scan import scan_subjects
from dokimi.report.summary import render, summarize

FILES = {"scripts/build.sh": "echo hi\n",
         "AGENTS.md": "# Notes\n\n- Build with `scripts/build.sh`.\n- Release with `scripts/release.sh`.\n"}


def _claim(status: str, **extra) -> dict:
    return {"file": "AGENTS.md", "line": 4, "status": status, "kind": "path", "claim": "scripts/release.sh",
            "why": "absent", **extra}


def _levels(claims: list[dict], **kw) -> list[str]:
    (subject,) = scan_subjects({"files": ["AGENTS.md"], "claims": claims}, **kw)
    return [f["level"] for f in subject["findings"]]


def _scan(root: Path, capsys, *argv: str) -> tuple[int, dict]:
    for rel, text in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(root), *argv, "--json"])
    assert args.func is cmd_repo_scan
    code = 0
    try:
        cmd_repo_scan(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _render(tmp_path: Path, doc: dict, fmt: str) -> str:
    out = tmp_path / "in"
    out.mkdir(exist_ok=True)
    (out / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    return render(summarize([str(out)]), fmt)


def _sarif_levels(tmp_path: Path, doc: dict) -> list[str]:
    """The SARIF level of each result at AGENTS.md line 4, where the failed claim is."""
    results = json.loads(_render(tmp_path, doc, "sarif"))["runs"][0]["results"]
    return [r["level"] for r in results
            if (r["locations"][0]["physicalLocation"].get("region") or {}).get("startLine") == 4]


def test_a_gated_failed_claim_is_an_error_annotation_at_its_line(tmp_path, capsys):
    code, doc = _scan(tmp_path / "r", capsys, "--fail-on", "fail")
    assert code == 1 and doc["status"] == "failed" and doc["verdict"] is None
    lines = _render(tmp_path, doc, "annotations").splitlines()
    assert lines[0] == "::notice title=repo scan::claims: 2 (ok 1, unresolved 0, fail 1)"  # the counts lead (#1861)
    assert lines[1] == "::error title=repo scan::failed: 1 claim(s) failed"
    assert lines[2].startswith("::error file=AGENTS.md,line=4,title=repo scan fail::AGENTS.md: path: `scripts/release.sh`")
    assert not [line for line in lines if line.startswith("::warning file=AGENTS.md")]
    assert _sarif_levels(tmp_path, doc) == ["error"]


def test_an_ungated_scan_keeps_the_failed_claim_a_warning(tmp_path, capsys):
    code, doc = _scan(tmp_path / "r", capsys)
    assert code == 0
    lines = _render(tmp_path, doc, "annotations").splitlines()
    assert lines[0] == "::notice title=repo scan::claims: 2 (ok 1, unresolved 0, fail 1)"  # the counts lead (#1861)
    assert lines[1].startswith("::warning file=AGENTS.md,line=4,title=repo scan fail::AGENTS.md: path:")
    assert not [line for line in lines if line.startswith("::error")]

def test_scan_subjects_makes_only_a_counted_failure_an_error_under_the_gate():
    assert _levels([_claim("fail_missing")], gate=True) == ["error"]
    assert _levels([_claim("fail_missing")]) == ["warn"]
    assert _levels([_claim("fail_missing")], gate=False) == ["warn"]


def test_scan_subjects_keeps_a_baselined_failure_info_under_the_gate():
    assert _levels([_claim("fail_missing", baselined=True)], gate=True) == ["info"]


def test_scan_subjects_keeps_an_unresolved_claim_info_under_the_gate():
    assert _levels([_claim("unresolved")], gate=True) == ["info"]
