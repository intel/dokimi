# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1929: ``repo scan`` names a tracked ``scan.toml``, ``scan.yaml`` or ``scan.yml`` it does not read.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the paragraph that starts
"`.github/dokimi/scan.toml` or `.dokimi/scan.toml` in the tree is the repository's own setting".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.commands.repo_scan import scan_subjects
from dokimi.repos.l0.config import CONFIG_PATHS, STRAY_CONFIG_DIRS, STRAY_CONFIG_NAMES, STRAY_CONFIG_PATHS
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: r2\nsource: {url: https://example.invalid/r2}\n"
                 "guidance:\n  instructions: all\n")
CLEAN = {"src/real_module.py": "", "AGENTS.md": "- See `src/real_module.py`.\n", MANIFEST: MANIFEST_TEXT}
BROKEN = {**CLEAN, "AGENTS.md": "- See `src/gone.py`.\n"}
READ = 'identifiers = "fail"\n'


def _text(path: str) -> str:
    return f"{path} is not read: the scan reads .github/dokimi/scan.toml or .dokimi/scan.toml"


def _scan(capsys, root: Path, files: dict[str, str], *flags: str, tree: dict[str, str] = CLEAN) -> tuple[int, dict[str, Any]]:
    for rel, text in {**tree, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / MANIFEST), "--json", *flags])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def test_the_list_is_four_directories_by_three_names_less_the_two_read_paths():
    # contract: "`dokimi/`, `.dokimi/`, `.github/dokimi/` or `.github/` (not the two read paths)"
    assert STRAY_CONFIG_DIRS == ("dokimi", ".dokimi", ".github/dokimi", ".github")
    assert STRAY_CONFIG_NAMES == ("scan.toml", "scan.yaml", "scan.yml")
    assert len(STRAY_CONFIG_PATHS) == 10 and not set(STRAY_CONFIG_PATHS) & set(CONFIG_PATHS)


@pytest.mark.parametrize("path", STRAY_CONFIG_PATHS)
def test_each_path_of_the_list_is_named_as_not_read_without_making_the_scan_incomplete(tmp_path, capsys, path):
    # contract: the file "is named in `scan_config.warnings` and in `warnings` as not read", and the scan is not `incomplete`
    _, doc = _scan(capsys, tmp_path, {path: 'identifiers = "fail"\n'})
    data = doc["data"]
    assert data["scan_config"]["warnings"] == [_text(path)]
    assert data["warnings"] == [_text(path)]
    assert data["incomplete"] is False and data["scan_config"]["source"] is None


@pytest.mark.parametrize("path", CONFIG_PATHS)
def test_a_read_path_alone_gives_no_warning(tmp_path, capsys, path):
    # contract: the two read paths are the exception to the warning
    _, doc = _scan(capsys, tmp_path, {path: READ})
    assert doc["data"]["scan_config"]["source"] == path
    assert doc["data"]["scan_config"]["warnings"] == [] and doc["data"]["warnings"] == []


def test_a_stray_file_beside_a_read_one_still_warns(tmp_path, capsys):
    # contract: a file that is not one of the two paths is never read, whether or not another one is
    _, doc = _scan(capsys, tmp_path, {".dokimi/scan.toml": READ, "dokimi/scan.toml": READ})
    assert doc["data"]["scan_config"]["source"] == ".dokimi/scan.toml"
    assert doc["data"]["warnings"] == [_text("dokimi/scan.toml")] == doc["data"]["scan_config"]["warnings"]


def test_with_both_read_files_the_both_files_warning_comes_first(tmp_path, capsys):
    # contract: "When the tree lists both, the scan reads `.github/dokimi/scan.toml`, ignores the other, and says so"
    _, doc = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": READ, ".dokimi/scan.toml": READ, ".github/scan.yml": ""})
    both = ".github/dokimi/scan.toml and .dokimi/scan.toml both exist: .github/dokimi/scan.toml is read, the settings in .dokimi/scan.toml are not applied"
    assert doc["data"]["warnings"] == [both, _text(".github/scan.yml")]


def test_a_settings_error_keeps_its_error_and_still_names_the_stray_file(tmp_path, capsys):
    # contract: "A file with an error is not replaced by the other one"
    _, doc = _scan(capsys, tmp_path, {".dokimi/scan.toml": "unknown_key = 1\n", ".github/scan.toml": ""})
    config = doc["data"]["scan_config"]
    assert config["errors"] == [".dokimi/scan.toml: unknown key(s) unknown_key"]
    assert config["warnings"] == [_text(".github/scan.toml")]


def test_two_stray_files_give_two_warnings_in_sorted_path_order(tmp_path, capsys):
    # contract: the file "is named in `scan_config.warnings` and in `warnings`", one warning per file
    _, doc = _scan(capsys, tmp_path, {".github/scan.yaml": "", "dokimi/scan.toml": "", ".dokimi/scan.yml": ""})
    assert doc["data"]["warnings"] == [_text(p) for p in (".dokimi/scan.yml", ".github/scan.yaml", "dokimi/scan.toml")]


@pytest.mark.parametrize("path", ["docs/dokimi/scan.toml", "tests/fixtures/.dokimi/scan.toml", "scan.toml",
                                  ".github/workflows/scan.toml", ".github/dokimi/nested/scan.yml", "dokimi/sub/scan.yaml",
                                  "dokimi/scan.json", ".github/Scan.toml", ".github/dokimi/other.toml"])
def test_a_nested_path_a_root_file_or_another_name_gives_no_warning(tmp_path, capsys, path):
    # contract: "the check is on the path alone" from the root of the tree, in the four directories only
    _, doc = _scan(capsys, tmp_path, {path: ""})
    assert doc["data"]["warnings"] == [] and doc["data"]["scan_config"]["warnings"] == []


def test_the_warning_changes_no_exit_code_count_or_incomplete_flag(tmp_path, capsys):
    # contract: the warning "does not make the scan `incomplete`"; a gate that passed still passes
    for name, tree, expected in (("clean", CLEAN, 0), ("broken", BROKEN, 1)):
        base_code, base = _scan(capsys, tmp_path / name, {}, "--fail-on", "fail", tree=tree)
        code, doc = _scan(capsys, tmp_path / f"{name}-stray", {"dokimi/scan.yaml": ""}, "--fail-on", "fail", tree=tree)
        assert (base_code, code) == (expected, expected)
        assert doc["data"]["warnings"] == [_text("dokimi/scan.yaml")] and base["data"]["warnings"] == []
        assert doc["data"]["incomplete"] is base["data"]["incomplete"] is False
        assert doc["data"]["counts"] == base["data"]["counts"]


def test_report_summary_places_the_scan_warning_finding_at_the_stray_file(tmp_path, capsys):
    # contract: the warning is a `scan-warning` finding "located at the file it is about"
    _, doc = _scan(capsys, tmp_path / "tree", {".github/scan.toml": ""})
    findings = [f for s in doc["subjects"] for f in s["findings"] if f["code"] == "scan-warning"]
    assert [(f["level"], f["file"], f["message"]) for f in findings] == [("warn", ".github/scan.toml", _text(".github/scan.toml"))]
    (tmp_path / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    rendered = render(summarize([str(tmp_path / "scan.json")]), "annotations")
    assert f"::warning file=.github/scan.toml,title=repo scan scan-warning::r2: {_text('.github/scan.toml')}" in rendered


def test_a_warning_names_the_longest_listed_file_it_starts_with():
    # contract: located at the file it is about, from the text alone
    payload = {"repo": {"id": "r"}, "files": ["AGENTS.md"], "claims": [], "warnings": [_text("dokimi/scan.toml"), _text("gone/scan.toml")]}
    repo = scan_subjects(payload, tree_files=["dokimi/scan.toml"])[-1]
    assert repo["subject"] == "r"
    assert [f["file"] for f in repo["findings"]] == ["dokimi/scan.toml", None]
