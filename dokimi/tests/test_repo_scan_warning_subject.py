# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1721: every `repo scan` warning is a finding of the repository's own subject, at the file it is about."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.cli import build_parser
from dokimi.commands.repo_scan import scan_subjects
from dokimi.report.summary import render, summarize

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: scan-warnings-repro\n"
                 "source: {url: https://github.com/example/scan-warnings-repro}\nguidance:\n  globs: [\"**/AGENTS.md\"]\n")


def _scan(capsys, root: Path, files: dict[str, str | bytes]) -> dict[str, Any]:
    for rel, content in {MANIFEST: MANIFEST_TEXT, "README.md": "# repro\n", **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content if isinstance(content, bytes) else content.encode())
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json"])
    args.func(args)
    return json.loads(capsys.readouterr().out)


def _report(tmp_path: Path, doc: dict[str, Any]) -> dict[str, Any]:
    (tmp_path / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    return summarize([str(tmp_path / "scan.json")])


def test_a_scan_with_no_guidance_file_reports_its_warnings_in_summary_and_annotations(tmp_path, capsys):
    doc = _scan(capsys, tmp_path / "tree", {})
    warnings = ["guidance glob matches no file: **/AGENTS.md", "no guidance file to scan"]
    assert doc["data"]["warnings"] == warnings
    assert doc["subjects"] == [{"subject": "scan-warnings-repro", "verdict": None, "findings": [
        {"level": "warn", "code": "scan-warning", "message": warnings[0], "file": MANIFEST, "line": None},
        {"level": "warn", "code": "scan-warning", "message": warnings[1], "file": None, "line": None}]}]
    report = _report(tmp_path, doc)
    md = render(report, "markdown")
    assert "| repo scan |" in md and "| scan-warnings-repro | repo scan | warn | " + MANIFEST + " | scan-warning |" in md
    assert "| scan-warnings-repro | repo scan | warn | — | scan-warning | no guidance file to scan |" in md
    assert render(report, "annotations").splitlines() == [
        f"::warning file={MANIFEST},title=repo scan scan-warning::scan-warnings-repro: {warnings[0]}",
        f"::warning title=repo scan scan-warning::scan-warnings-repro: {warnings[1]}"]


def test_a_settings_error_is_at_scan_toml_and_not_under_the_guidance_file(tmp_path, capsys):
    doc = _scan(capsys, tmp_path / "tree", {"AGENTS.md": "# Notes\n\n- See `README.md`.\n",
                                            ".dokimi/scan.toml": 'gitignore = "ignore"\n'})
    by_subject = {s["subject"]: s["findings"] for s in doc["subjects"]}
    assert [f["code"] for f in by_subject["AGENTS.md"]] == []
    (finding,) = by_subject["scan-warnings-repro"]
    assert (finding["file"], finding["message"]) == (".dokimi/scan.toml", ".dokimi/scan.toml: unknown key(s) gitignore")
    assert "::warning file=.dokimi/scan.toml,title=repo scan scan-warning::" in render(_report(tmp_path, doc), "annotations")
    assert list(by_subject) == ["AGENTS.md", "scan-warnings-repro"]


def test_a_guidance_file_that_cannot_be_scanned_has_its_warning_at_that_file(tmp_path, capsys):
    doc = _scan(capsys, tmp_path / "tree", {"AGENTS.md": b"# Notes\n\x00\n"})
    (warning,) = [w for w in doc["data"]["warnings"] if w.startswith("guidance file not scanned: ")]
    findings = {s["subject"]: s["findings"] for s in doc["subjects"]}["scan-warnings-repro"]
    assert [(f["file"], f["message"]) for f in findings if f["code"] == "scan-warning"][0] == ("AGENTS.md", warning)


def test_the_warning_file_comes_from_the_text_and_a_longer_guidance_name_wins():
    payload = {"repo": {"id": "r", "manifest": "<default>"}, "files": ["a.md", "a.md: b/c.md"],
               "warnings": ["guidance file not scanned: a.md: b/c.md: why", "guidance glob matches no file: x", "other"]}
    subject = scan_subjects(payload)[-1]
    assert (subject["subject"], [f["file"] for f in subject["findings"]]) == ("r", ["a.md: b/c.md", None, None])


def test_a_scan_with_no_warning_has_no_repository_subject():
    subjects = scan_subjects({"repo": {"id": "r"}, "files": ["AGENTS.md"], "claims": [], "warnings": []})
    assert [s["subject"] for s in subjects] == ["AGENTS.md"]
