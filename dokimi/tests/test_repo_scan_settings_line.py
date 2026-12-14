# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1858: ``repo scan`` and ``report summary`` name the settings the scan applied, so a ``scan.toml`` at a path the scan
does not read shows as ``settings: none (defaults)``.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the paragraph that starts "The settings the
scan applied are named".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.commands.repo_scan import scan_subjects
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.repos.l0.settings_note import applied_settings_note
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: r2\nsource: {url: https://example.invalid/r2}\n"
                 "guidance:\n  instructions: all\n")
TREE = {"src/real_module.py": "", "AGENTS.md": "- Call `frobnicate_widget_table` before a release.\n", MANIFEST: MANIFEST_TEXT}
ENTRY = '\n[[ignore]]\npattern = "{}"\nreason = "r"\n'


def _scan(capsys, root: Path, files: dict[str, str], *flags: str) -> tuple[int, str]:
    for rel, text in {**TREE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / MANIFEST), *flags])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, capsys.readouterr().out


def _settings(doc: dict[str, Any]) -> list[tuple[str, str, str | None]]:
    return [(f["level"], f["message"], f["file"]) for s in doc["subjects"] for f in s["findings"] if f["code"] == "settings"]


def _block(toml: str) -> dict[str, Any]:
    config = parse_config(toml)
    assert config.errors == ()
    return apply_config([], config, [])


def test_a_scan_toml_the_scan_does_not_read_shows_as_none_where_the_read_one_names_its_keys(tmp_path, capsys):
    # contract: "`settings: none (defaults)`" for a scan that read no file, the file and its non-default keys otherwise
    read = {".github/dokimi/scan.toml": 'identifiers = "fail"\n'}
    moved = {".github/scan.toml": 'identifiers = "fail"\n'}
    code, out = _scan(capsys, tmp_path / "read", read, "--json", "--fail-on", "fail")
    doc = json.loads(out)
    assert (code, _settings(doc)) == (1, [("info", "settings: .github/dokimi/scan.toml (identifiers fail)", ".github/dokimi/scan.toml")])
    code, out = _scan(capsys, tmp_path / "moved", moved, "--json", "--fail-on", "fail")
    doc = json.loads(out)
    assert (code, doc["data"]["counts"]["fail"]) == (0, 0)  # the gate is as before: it passes
    assert [(level, message, Path(file).as_posix().endswith(MANIFEST)) for level, message, file in _settings(doc)] == [
        ("info", "settings: none (defaults)", True)]
    scan = tmp_path / "scan.json"
    scan.write_text(out, encoding="utf-8")
    assert "| r2 | repo scan | info | " in render(summarize([str(scan)]), "markdown")
    assert any(line.endswith("r2: settings: none (defaults)") for line in render(summarize([str(scan)]), "annotations").splitlines())


def test_the_text_output_prints_the_line_after_the_claims_line(tmp_path, capsys):
    # contract: "`print_scan_text` prints it as one line too" (`settings: ...`)
    _, out = _scan(capsys, tmp_path, {".dokimi/scan.toml": 'identifiers = "fail"\n' + ENTRY.format("a_*")})
    lines = out.splitlines()
    assert lines[1].lstrip().startswith("claims: ")
    assert lines[2] == "  settings: .dokimi/scan.toml (identifiers fail, 1 [[ignore]] entry)"


@pytest.mark.parametrize(("toml", "keys"), [
    ('identifiers = "fail"\n', "identifiers fail"),
    ('gitignored = "ignore"\n', "gitignored ignore"),
    ('generated = "ignore"\n', "generated ignore"),
    ('dependencies = "ignore"\n', "dependencies ignore"),
    ('identifiers = "fail"\ngitignored = "ignore"\ngenerated = "ignore"\ndependencies = "ignore"\n',
     "identifiers fail, gitignored ignore, generated ignore, dependencies ignore"),
    (ENTRY.format("a_*"), "1 [[ignore]] entry"),
    (ENTRY.format("a_*") + ENTRY.format("b_*"), "2 [[ignore]] entries"),
    ('generated = "ignore"\n' + ENTRY.format("a_*") + ENTRY.format("b_*"), "generated ignore, 2 [[ignore]] entries"),
])
def test_the_line_lists_each_non_default_setting_and_the_entries(toml, keys):
    # contract: "the file and its non-default keys: `identifiers fail`, `gitignored ignore`, `generated ignore`, `dependencies ignore`"
    block = _block(toml)
    block["source"] = "s.toml"
    assert applied_settings_note(block) == f"settings: s.toml ({keys})"


def test_a_file_that_sets_only_default_values_reads_defaults():
    # contract: "a file that sets only default values reads `(defaults)`"
    block = _block('identifiers = "unresolved"\ngitignored = "unresolved"\ngenerated = "unresolved"\ndependencies = "unresolved"\n')
    assert applied_settings_note({**block, "source": "s.toml"}) == "settings: s.toml (defaults)"
    assert applied_settings_note({**block, "source": "s.toml", "ignore": []}) == "settings: s.toml (defaults)"


def test_a_file_with_an_error_is_not_applied(tmp_path, capsys):
    # contract: "a file with an error reads `(not applied: 1 error)`", since an error discards every setting
    code, out = _scan(capsys, tmp_path, {".dokimi/scan.toml": 'identifiers = "fail"\nunknown = 1\n'}, "--json", "--fail-on", "fail")
    doc = json.loads(out)
    assert _settings(doc) == [("info", "settings: .dokimi/scan.toml (not applied: 1 error)", ".dokimi/scan.toml")]
    assert code == 1 and doc["data"]["incomplete"] is True  # the error, not the line, makes it incomplete
    assert applied_settings_note({"source": "s.toml", "errors": ["a", "b"], "identifiers": "unresolved"}) == (
        "settings: s.toml (not applied: 2 errors)")


def test_with_both_files_the_line_names_the_one_read_and_repeats_no_warning(tmp_path, capsys):
    # contract: "when both files exist the line names the one that is read and does not repeat the warning"
    both = {".github/dokimi/scan.toml": 'identifiers = "fail"\n', ".dokimi/scan.toml": 'gitignored = "ignore"\n'}
    code, out = _scan(capsys, tmp_path, both, "--json")
    doc = json.loads(out)
    assert _settings(doc) == [("info", "settings: .github/dokimi/scan.toml (identifiers fail)", ".github/dokimi/scan.toml")]
    assert len(doc["data"]["scan_config"]["warnings"]) == 1 and "both exist" in doc["data"]["warnings"][-1]
    assert "both exist" not in _settings(doc)[0][1]


@pytest.mark.parametrize("scan_config", [None, "text", ["source"], 3])
def test_a_report_with_no_scan_config_dict_has_no_line_and_no_finding(scan_config):
    # contract: "A payload with no `scan_config` dict (an older report) has no such finding"
    assert applied_settings_note(scan_config) is None
    payload = {"files": ["AGENTS.md"], "claims": [], "scan_config": scan_config}
    assert [s["subject"] for s in scan_subjects(payload)] == ["AGENTS.md"]
    assert [s["subject"] for s in scan_subjects({"files": ["AGENTS.md"], "claims": []})] == ["AGENTS.md"]


def test_a_source_of_the_wrong_type_has_no_line_and_a_block_without_one_reads_as_defaults():
    # contract: "`settings: none (defaults)`": the block of an older report may lack `source`; a wrong type is not read
    assert applied_settings_note({"source": 3}) is None
    assert applied_settings_note({"source": ["s.toml"]}) is None
    assert applied_settings_note({}) == "settings: none (defaults)"
    assert applied_settings_note({"source": "s.toml", "ignore": "text", "errors": "text", "identifiers": ["fail"]}) == (
        "settings: s.toml (defaults)")


def test_the_finding_is_at_the_settings_file_else_at_the_manifest():
    # contract: "an `info` finding `settings` ... at `scan_config.source`, else at the manifest"
    inside = {"files": ["AGENTS.md"], "claims": [], "repo": {"id": "r", "manifest": MANIFEST}}
    for config, where in (({"source": "s.toml"}, "s.toml"), ({"source": None}, MANIFEST)):
        (_, repo) = scan_subjects({**inside, "scan_config": config})
        assert [(f["level"], f["code"], f["file"]) for f in repo["findings"]] == [("info", "settings", where)]
    (_, repo) = scan_subjects({**inside, "repo": {"id": "r", "manifest": "<default>"}, "scan_config": {"source": None}})
    assert [f["file"] for f in repo["findings"]] == [None]
