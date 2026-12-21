# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1721: every `repo scan` warning is a finding of the repository's own subject, at the file it is about."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.commands.repo_scan import scan_subjects
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: scan-warnings-repro\n"
                 "source: {url: https://github.com/example/scan-warnings-repro}\nguidance:\n  globs: [\"**/AGENTS.md\"]\n")


def _scan(capsys, root: Path, files: dict[str, str | bytes]) -> dict[str, Any]:
    for rel, content in {MANIFEST: MANIFEST_TEXT, "README.md": "# repro\n", **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content if isinstance(content, bytes) else content.encode())
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json"])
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
        {"level": "warn", "code": "scan-warning", "message": warnings[1], "file": None, "line": None},
        {"level": "info", "code": "settings", "message": "settings: none (defaults)", "file": MANIFEST, "line": None}]}]
    report = _report(tmp_path, doc)
    md = render(report, "markdown")
    assert "| repo scan |" in md and "| scan-warnings-repro | repo scan | warn | " + MANIFEST + " | scan-warning |" in md
    assert "| scan-warnings-repro | repo scan | warn | — | scan-warning | no guidance file to scan |" in md
    annotations = render(report, "annotations").splitlines()
    assert [line for line in annotations if not line.startswith("::notice")] == [  # the settings notice is no warning
        f"::warning file={MANIFEST},title=repo scan scan-warning::scan-warnings-repro: {warnings[0]}",
        f"::warning title=repo scan scan-warning::scan-warnings-repro: {warnings[1]}"]


def test_a_settings_error_is_at_scan_toml_and_not_under_the_guidance_file(tmp_path, capsys):
    doc = _scan(capsys, tmp_path / "tree", {"AGENTS.md": "# Notes\n\n- See `README.md`.\n",
                                            "README.md": "# repro\n\n- `AGENTS.md`\n",  # a doc with a claim, so the note names it (#1753)
                                            ".dokimi/scan.toml": 'gitignore = "ignore"\n'})
    by_subject = {s["subject"]: s["findings"] for s in doc["subjects"]}
    assert [f["code"] for f in by_subject["AGENTS.md"]] == []
    finding, note, settings = by_subject["scan-warnings-repro"]  # README.md, named and not scanned: the note of #1731
    assert (note["code"], note["file"]) == ("referenced-unscanned", MANIFEST)
    assert (settings["code"], settings["file"], settings["message"]) == (
        "settings", ".dokimi/scan.toml", "settings: .dokimi/scan.toml (not applied: 1 error)")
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


def _scan_with_manifest_file(capsys, root: Path, manifest: Path, files: dict[str, str | bytes]) -> dict[str, Any]:
    for rel, content in {"README.md": "# repro\n", **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content if isinstance(content, bytes) else content.encode())
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(MANIFEST_TEXT, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest-file", str(manifest), "--json"])
    args.func(args)
    return json.loads(capsys.readouterr().out)


def _located(doc: dict[str, Any], prefix: str) -> list[str | None]:
    (subject,) = [s for s in doc["subjects"] if s["subject"] == "scan-warnings-repro"]
    return [f["file"] for f in subject["findings"] if f["message"].startswith(prefix)]


def test_a_manifest_file_in_the_tree_is_where_an_unmatched_glob_is_reported(tmp_path, capsys):
    root = tmp_path / "tree"
    doc = _scan_with_manifest_file(capsys, root, root / "config" / "check.yaml", {})
    assert doc["data"]["repo"]["manifest"] == ".agent-eval/repo-eval.yaml"
    assert _located(doc, "guidance glob matches no file: ") == ["config/check.yaml"]


def test_a_manifest_file_outside_the_tree_leaves_its_warnings_unlocated(tmp_path, capsys):
    doc = _scan_with_manifest_file(capsys, tmp_path / "tree", tmp_path / "outside" / "check.yaml", {})
    assert _located(doc, "guidance glob matches no file: ") == [None]
    assert _located(doc, "no guidance file") == [None]


def test_an_also_scan_miss_is_at_the_manifest(tmp_path, capsys):
    text = MANIFEST_TEXT + "  also_scan: [CONTRIBUTING.md]\n"
    doc = _scan(capsys, tmp_path / "tree", {MANIFEST: text, "AGENTS.md": "# Notes\n"})
    assert _located(doc, "guidance/also_scan matches no file: ") == [MANIFEST]


def test_an_unreadable_build_file_has_its_warning_at_that_file(tmp_path, capsys):
    doc = _scan(capsys, tmp_path / "tree", {
        "AGENTS.md": '# Notes\n\n```starlark\nload("//:defs.bzl", "m")\n```\n',
        "BUILD": "", "MODULE.bazel": 'module(name = "case")\n', "defs.bzl": b"def m(name):\n    pass\n\0"})
    assert "build file not scanned: defs.bzl: binary (a NUL byte)" in doc["data"]["warnings"]
    assert _located(doc, "build file not scanned: ") == ["defs.bzl"]


def test_the_warning_file_comes_from_the_settings_and_the_manifest_the_payload_names():
    def files(payload, **kw):
        return [f["file"] for f in scan_subjects(payload, **kw)[-1]["findings"] if f["code"] == "scan-warning"]

    settings = {"source": ".dokimi/scan.toml", "errors": ["bad key"]}
    warnings = ["bad key", "guidance glob matches no file: x"]
    assert files({"repo": {"id": "r", "manifest": "m.yaml"}, "warnings": warnings, "scan_config": settings}) == [".dokimi/scan.toml", "m.yaml"]
    assert files({"warnings": warnings, "scan_config": {"source": ".dokimi/scan.toml", "errors": []}}) == [None, None]
    assert files({"warnings": warnings, "scan_config": {"errors": ["bad key"]}}) == [None, None]
    assert files({"warnings": warnings, "scan_config": {"source": ".dokimi/scan.toml"}}) == [None, None]
    assert files({"repo": {"id": "r", "manifest": "<default>"}, "warnings": warnings[1:]}) == [None]
    assert files({"repo": {"manifest": "m.yaml"}, "warnings": warnings[1:]}, manifest_source=()) == [None]
    assert files({"warnings": ["build file not scanned: nowhere.bzl: why"]}, tree_files=["other.bzl"]) == [None]
    assert scan_subjects({"warnings": ["x"]})[-1]["subject"] == "repository"


def test_a_passed_gate_gives_the_warning_subject_the_verdict_of_the_file_subjects():
    payload = {"repo": {"id": "r"}, "files": ["AGENTS.md"], "claims": [], "warnings": ["w"]}
    assert [(s["subject"], s["verdict"]) for s in scan_subjects(payload, verdict="pass")] == [("AGENTS.md", "pass"), ("r", "pass")]
    assert [s["verdict"] for s in scan_subjects(payload)] == [None, None]


def test_a_scan_with_no_warning_has_no_repository_subject():
    subjects = scan_subjects({"repo": {"id": "r"}, "files": ["AGENTS.md"], "claims": [], "warnings": []})
    assert [s["subject"] for s in subjects] == ["AGENTS.md"]
