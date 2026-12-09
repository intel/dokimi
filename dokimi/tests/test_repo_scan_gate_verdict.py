# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1702: a `repo scan --fail-on fail` that passes carries `verdict: pass`; without the gate it stays report only."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.commands.repo import cmd_repo_scan
from dokimi.report.summary import render_markdown, summarize
from repo_eval_fixture import cli_parser

GOOD = {"scripts/build.sh": "echo hi\n", "AGENTS.md": "# Notes\n\n- Build with `scripts/build.sh`.\n"}
BAD = {**GOOD, "src/widget.py": "x = 1\n","AGENTS.md": "# Notes\n\n- Build with `scripts/build.sh`.\n\nThe entry point is `src/gone.py`.\n"}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, *argv: str) -> tuple[int, dict]:
    args = cli_parser().parse_args(["repo", "scan", *argv, "--json"])
    assert args.func is cmd_repo_scan  # imported by name, so scripts/mutate_changed.py picks this file for repo.py
    code = 0
    try:
        cmd_repo_scan(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _summary(tmp_path: Path, doc: dict) -> dict:
    out = tmp_path / "summary-in"
    out.mkdir(exist_ok=True)
    (out / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    return summarize([str(out)])


def test_a_passed_gate_carries_a_pass_verdict_the_summary_shows(tmp_path, capsys):
    code, doc = _scan(capsys, str(_write(tmp_path / "r", GOOD)), "--fail-on", "fail")
    assert code == 0 and doc["status"] == "complete"
    assert doc["verdict"] == "pass"
    assert doc["subjects"] and {s["verdict"] for s in doc["subjects"]} == {"pass"}
    summary = _summary(tmp_path, doc)
    assert summary["overall"] == "pass" and [c["state"] for c in summary["checks"]] == ["pass"]
    assert render_markdown(summary).startswith("## dokimi summary: pass")


def test_a_scan_without_the_gate_stays_report_only(tmp_path, capsys):
    code, doc = _scan(capsys, str(_write(tmp_path / "r", GOOD)))
    assert code == 0 and doc["status"] == "complete"
    assert doc["verdict"] is None and {s["verdict"] for s in doc["subjects"]} == {None}
    summary = _summary(tmp_path, doc)
    assert summary["overall"] == "report_only" and [c["state"] for c in summary["checks"]] == ["report_only"]


def test_a_failed_gate_stays_failed_with_no_verdict(tmp_path, capsys):
    code, doc = _scan(capsys, str(_write(tmp_path / "r", BAD)), "--fail-on", "fail")
    assert code == 1 and doc["status"] == "failed"
    assert doc["verdict"] is None and {s["verdict"] for s in doc["subjects"]} == {None}
    assert doc["reason"]
    assert _summary(tmp_path, doc)["overall"] == "failed"


def test_a_gate_that_passes_on_a_baselined_failure_carries_pass(tmp_path, capsys):
    root = _write(tmp_path / "r", BAD)
    base = tmp_path / "base.json"
    _scan(capsys, str(root), "--out", str(base))
    code, doc = _scan(capsys, str(root), "--baseline", str(base), "--fail-on", "fail")
    assert code == 0 and doc["status"] == "complete" and doc["data"]["baseline"]["known"] == 1
    assert doc["verdict"] == "pass" and {s["verdict"] for s in doc["subjects"]} == {"pass"}
