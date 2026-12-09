# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1704: ``repo scan`` reads ``scan.toml`` from ``.github/dokimi/`` first, then ``.dokimi/``.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the ``scan.toml`` entry of §8's scan settings.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from repo_eval_fixture import cli_parser

GITHUB = ".github/dokimi/scan.toml"
LEGACY = ".dokimi/scan.toml"
TREE = {
    ".gitignore": ".asv/\n",
    "AGENTS.md": "### Notes\n\n- Benchmark results go to `.asv/`.\n- `sibling_pkg` is a sibling package.\n",
    "src/real.py": "def real_name(): ...\n",
}
IGNORE_SIBLING = '[[ignore]]\npattern = "sibling_pkg"\nkind = "identifier"\nreason = "a sibling package"\n'


def _scan(capsys, tmp_path: Path, files: dict[str, str], *flags: str) -> tuple[int, dict[str, Any]]:
    root = tmp_path / "repo"
    for rel, text in {**TREE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), *flags, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _by_claim(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["claim"]: c for c in data["claims"]}


def test_a_tree_with_only_the_github_file_applies_its_settings_and_names_it(tmp_path, capsys):
    # contract: ".github/dokimi/scan.toml or .dokimi/scan.toml ... scan_config.source names it"; the reason names the file read
    _, data = _scan(capsys, tmp_path, {GITHUB: 'gitignored = "ignore"\n' + IGNORE_SIBLING})
    claims = _by_claim(data)
    assert claims[".asv/"]["status"] == claims["sibling_pkg"]["status"] == "unresolved_ignored"
    assert claims[".asv/"]["why"].startswith('ignored by .github/dokimi/scan.toml (`gitignored = "ignore"`): .gitignore:1')
    assert claims["sibling_pkg"]["why"].startswith("ignored by .github/dokimi/scan.toml (`sibling_pkg`: a sibling package)")
    assert data["scan_config"]["source"] == GITHUB
    assert data["scan_config"]["errors"] == [] and data["scan_config"]["warnings"] == []
    assert data["incomplete"] is False and not [w for w in data["warnings"] if "scan.toml" in w]


def test_a_tree_with_no_scan_toml_names_the_legacy_file_in_the_identifier_hint(tmp_path, capsys):
    # contract: the default settings are the `.dokimi/scan.toml` spelling; the hint says where to set identifiers = "fail"
    _, data = _scan(capsys, tmp_path, {})
    why = _by_claim(data)["sibling_pkg"]["why"]
    assert data["scan_config"]["source"] is None
    assert why.endswith('so it does not fail unless .dokimi/scan.toml sets identifiers = "fail"')


def test_the_identifier_hint_names_the_github_file_when_it_is_the_one_read(tmp_path, capsys):
    # contract: the reason names the file read
    _, data = _scan(capsys, tmp_path, {GITHUB: 'gitignored = "ignore"\n'})
    assert _by_claim(data)["sibling_pkg"]["why"].endswith('unless .github/dokimi/scan.toml sets identifiers = "fail"')


def test_with_both_files_the_github_one_is_read_and_the_other_is_named_in_a_warning(tmp_path, capsys):
    # contract: "When the tree lists both, the scan reads `.github/dokimi/scan.toml`, ignores the other, and says so"
    code, data = _scan(capsys, tmp_path, {GITHUB: 'gitignored = "ignore"\n', LEGACY: IGNORE_SIBLING}, "--fail-on", "fail")
    claims = _by_claim(data)
    assert claims[".asv/"]["status"] == "unresolved_ignored"
    assert claims["sibling_pkg"]["status"] == "unresolved_identifier"  # the `.dokimi` entry is not applied
    assert data["scan_config"]["source"] == GITHUB and data["scan_config"]["ignore"] == []
    [warning] = data["scan_config"]["warnings"]
    assert GITHUB in warning and LEGACY in warning and warning in data["warnings"]
    assert data["scan_config"]["errors"] == []


def test_the_both_files_warning_neither_makes_the_scan_incomplete_nor_fails_the_gate(tmp_path, capsys):
    # contract: "this warning does not make the scan `incomplete`"
    code, data = _scan(capsys, tmp_path, {GITHUB: 'gitignored = "ignore"\n', LEGACY: IGNORE_SIBLING}, "--fail-on", "fail")
    assert data["incomplete"] is False and data["incomplete_reasons"] == []
    assert code == 0


def test_a_broken_github_file_reports_its_own_path_and_does_not_fall_back(tmp_path, capsys):
    # contract: "A file with an error is not replaced by the other one"
    code, data = _scan(capsys, tmp_path, {GITHUB: 'gitignore = "ignore"\n', LEGACY: 'gitignored = "ignore"\n'}, "--fail-on", "fail")
    block = data["scan_config"]
    assert block["source"] == GITHUB and block["gitignored"] == "unresolved"
    assert len(block["errors"]) == 1 and block["errors"][0].startswith(f"{GITHUB}: unknown key(s) gitignore")
    assert _by_claim(data)[".asv/"]["status"] == "unresolved"  # the `.dokimi` setting is not used
    assert data["incomplete"] is True and code == 1


def test_a_github_file_that_is_a_dangling_link_reports_its_own_path(tmp_path, capsys):
    # contract: "A file with an error is not replaced by the other one"
    root = tmp_path / "repo"
    (root / ".github/dokimi").mkdir(parents=True)
    (root / GITHUB).symlink_to("nowhere.toml")
    _, data = _scan(capsys, tmp_path, {LEGACY: 'gitignored = "ignore"\n'})
    block = data["scan_config"]
    assert block["source"] == GITHUB and block["gitignored"] == "unresolved"
    assert block["errors"] and block["errors"][0].startswith(f"{GITHUB}: ")
