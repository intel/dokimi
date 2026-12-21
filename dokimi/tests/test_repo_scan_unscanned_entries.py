# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1753: a `scan.toml` `[[unscanned]]` entry acknowledges a doc or an instruction file the scan does not read.

The acknowledged file stays in the report with its reason, out of the `named by the guidance, not scanned` line (and
the `referenced-unscanned` finding the job's `::notice` comes from) and out of the `instruction file not scanned`
warning. Each listed doc carries the counts it would give, in no total (contract §8, `referenced_unscanned`).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.artifacts import schema_errors
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: toy
source: {url: https://github.com/example/toy}
guidance:
  globs: [AGENTS.md]
"""
AGENTS = "# Toy\n\nRead `CHANGELOG.md` and `SECURITY.md`.\n"
TREE = {
    "AGENTS.md": AGENTS,
    "vendor/CLAUDE.md": "vendored rules\n",
    "CHANGELOG.md": "# Changes\n\n- moved `old/gone.py`\n",  # old/ is there, gone.py is not: a fail
    "SECURITY.md": "Report at https://example.com/security\n",  # an external link only: no claim
    "old/keep.py": "x = 1\n",
}
SETTINGS = ".github/dokimi/scan.toml"
CHANGELOG = '[[unscanned]]\npath = "CHANGELOG.md"\nreason = "release history"\n'
VENDOR = '[[unscanned]]\npath = "vendor/*.md"\nreason = "vendored rules"\n'
CHANGELOG_COUNTS = {"ok": 0, "unresolved": 0, "fail": 1, "total": 1}
NO_CLAIMS = {"ok": 0, "unresolved": 0, "fail": 0, "total": 0}


def _repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"), *flags])
    args.func(args)
    return capsys.readouterr().out


def _doc(root: Path, capsys) -> dict:
    return json.loads(_scan(root, capsys, "--json"))


def _findings(doc: dict, code: str) -> list[dict]:
    return [f for s in doc["subjects"] for f in s["findings"] if f["code"] == code]


def _notices(tmp_path: Path, doc: dict) -> list[str]:
    (tmp_path / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    return [line for line in render(summarize([str(tmp_path / "scan.json")]), "annotations").splitlines()
            if "referenced-unscanned" in line]


def test_a_listed_doc_carries_the_counts_it_would_give(tmp_path, capsys):
    data = _doc(_repo(tmp_path, TREE), capsys)["data"]
    assert data["referenced_unscanned"] == [
        {"file": "CHANGELOG.md", "named_by": ["AGENTS.md:3"], "counts": CHANGELOG_COUNTS},
        {"file": "SECURITY.md", "named_by": ["AGENTS.md:3"], "counts": NO_CLAIMS}]
    assert schema_errors("repo_readiness.v1", data) == []


def test_a_doc_with_no_claim_is_out_of_the_notice_without_an_entry(tmp_path, capsys):
    root = _repo(tmp_path / "repo", TREE)
    line = "  named by the guidance, not scanned: CHANGELOG.md (AGENTS.md:3); list it under guidance.also_scan to check it"
    assert line in _scan(root, capsys).splitlines()  # SECURITY.md has nothing to check
    (notice,) = _notices(tmp_path, _doc(root, capsys))
    assert "CHANGELOG.md (AGENTS.md:3)" in notice and "SECURITY.md" not in notice


def test_a_doc_acknowledged_by_its_path_keeps_its_reason_and_leaves_the_notice(tmp_path, capsys):
    root = _repo(tmp_path / "repo", {**TREE, SETTINGS: CHANGELOG})
    doc = _doc(root, capsys)
    (entry, _) = doc["data"]["referenced_unscanned"]
    assert entry == {"file": "CHANGELOG.md", "named_by": ["AGENTS.md:3"], "counts": CHANGELOG_COUNTS,
                     "acknowledged": "release history"}
    assert doc["data"]["incomplete"] is False and doc["data"]["scan_config"]["errors"] == []
    assert _findings(doc, "referenced-unscanned") == [] and _notices(tmp_path, doc) == []
    out = _scan(root, capsys).splitlines()
    assert not any("named by the guidance" in line for line in out)
    assert "  acknowledged in .github/dokimi/scan.toml, not scanned: CHANGELOG.md" in out
    assert "  settings: .github/dokimi/scan.toml (1 [[unscanned]] entry)" in out


def test_a_doc_acknowledged_by_a_glob_leaves_the_notice_and_the_other_stays(tmp_path, capsys):
    agents = "- `docs/vendor/lib.md`\n- `docs/guide.md`\n"
    files = {"AGENTS.md": agents, "docs/vendor/lib.md": "- `AGENTS.md`\n", "docs/guide.md": "- `AGENTS.md`\n",
             SETTINGS: '[[unscanned]]\npath = "docs/vendor/*.md"\nreason = "upstream docs"\n'}
    root = _repo(tmp_path / "repo", files)
    doc = _doc(root, capsys)
    assert [(x["file"], x.get("acknowledged")) for x in doc["data"]["referenced_unscanned"]] == [
        ("docs/guide.md", None), ("docs/vendor/lib.md", "upstream docs")]
    (notice,) = _notices(tmp_path, doc)
    assert "docs/guide.md (AGENTS.md:2)" in notice and "docs/vendor" not in notice
    assert ("  named by the guidance, not scanned: docs/guide.md (AGENTS.md:2); list it under guidance.also_scan "
            "to check it") in _scan(root, capsys).splitlines()


def test_an_acknowledged_instruction_file_has_no_warning_and_is_kept_with_its_reason(tmp_path, capsys):
    data = _doc(_repo(tmp_path, {**TREE, SETTINGS: VENDOR}), capsys)["data"]
    assert not [w for w in data["warnings"] if "instruction file not scanned" in w]
    assert data["scan_config"]["unscanned"] == [
        {"path": "vendor/*.md", "reason": "vendored rules", "line": 1, "matched": ["vendor/CLAUDE.md"]}]
    assert schema_errors("repo_readiness.v1", data) == []


def test_without_an_entry_the_instruction_file_warns_as_before(tmp_path, capsys):
    data = _doc(_repo(tmp_path, {**TREE, SETTINGS: CHANGELOG}), capsys)["data"]
    assert data["warnings"] == ["instruction file not scanned: vendor/CLAUDE.md (claude-code); "
                                "add it to guidance.globs or set guidance.instructions: all"]
    assert data["incomplete"] is False


def test_a_file_counts_for_the_first_entry_that_matches_it(tmp_path, capsys):
    toml = CHANGELOG + '[[unscanned]]\npath = "*.md"\nreason = "every doc"\n'
    doc = _doc(_repo(tmp_path, {**TREE, SETTINGS: toml}), capsys)
    assert [(e["path"], e["line"], e["matched"]) for e in doc["data"]["scan_config"]["unscanned"]] == [
        ("CHANGELOG.md", 1, ["CHANGELOG.md"]), ("*.md", 4, ["SECURITY.md", "vendor/CLAUDE.md"])]  # fnmatch: `*` takes `/`
    assert [x["acknowledged"] for x in doc["data"]["referenced_unscanned"]] == ["release history", "every doc"]


def test_an_entry_that_matches_nothing_is_an_info_finding_at_its_line(tmp_path, capsys):
    toml = CHANGELOG + '\n[[unscanned]]\npath = "docs/gone.md"\nreason = "moved"\n'
    doc = _doc(_repo(tmp_path, {**TREE, SETTINGS: toml}), capsys)
    assert _findings(doc, "unused_unscanned") == [
        {"level": "info", "code": "unused_unscanned", "message": "[[unscanned]] entry docs/gone.md matched no file; "
         "remove it or fix its path", "file": SETTINGS, "line": 5}]


@pytest.mark.parametrize("toml, error", [
    ('[[unscanned]]\npath = "CHANGELOG.md"\n', "unscanned entry 1 ('CHANGELOG.md') needs a reason"),
    ('[[unscanned]]\npath = "CHANGELOG.md"\nreason = " "\n', "unscanned entry 1 ('CHANGELOG.md') needs a reason"),
    ('[[unscanned]]\npath = 3\nreason = "r"\n', "unscanned entry 1 needs a non-empty path"),
    ('[[unscanned]]\nreason = "r"\n', "unscanned entry 1 needs a non-empty path"),
    ('[[unscanned]]\npath = "CHANGELOG.md"\nreason = "r"\nkind = "doc"\n',
     "unscanned entry 1 ('CHANGELOG.md') has unknown key(s) kind"),
    ('unscanned = "CHANGELOG.md"\n', "unscanned must be a list of [[unscanned]] tables, not str"),
])
def test_a_broken_entry_is_an_error_of_the_file(tmp_path, capsys, toml, error):
    data = _doc(_repo(tmp_path, {**TREE, SETTINGS: toml}), capsys)["data"]
    assert data["scan_config"]["errors"] == [f"{SETTINGS}: {error}"]
    assert data["incomplete"] is True and data["incomplete_reasons"] == [f"{SETTINGS}: {error}"]


def test_an_error_elsewhere_in_the_file_discards_a_valid_entry(tmp_path, capsys):
    data = _doc(_repo(tmp_path, {**TREE, SETTINGS: "bad = 1\n" + CHANGELOG}), capsys)["data"]
    assert data["scan_config"]["unscanned"] == []  # the whole file is discarded, as for [[ignore]]
    assert "acknowledged" not in data["referenced_unscanned"][0]


def test_an_acknowledged_doc_that_scans_clean_is_stale(tmp_path, capsys):
    files = {**TREE, "CHANGELOG.md": "- `old/keep.py`\n", SETTINGS: CHANGELOG}
    doc = _doc(_repo(tmp_path, files), capsys)
    assert _findings(doc, "stale_unscanned") == [
        {"level": "info", "code": "stale_unscanned", "message": "[[unscanned]] entry CHANGELOG.md: the doc now scans "
         "clean (1 ok, 0 unresolved, 0 fail); drop the entry or list it under guidance.also_scan",
         "file": SETTINGS, "line": 1}]


def test_an_acknowledged_doc_that_still_fails_is_not_stale(tmp_path, capsys):
    doc = _doc(_repo(tmp_path, {**TREE, SETTINGS: CHANGELOG}), capsys)
    assert _findings(doc, "stale_unscanned") == [] and _findings(doc, "unused_unscanned") == []


def test_an_unresolved_claim_an_ignore_settles_is_not_open(tmp_path, capsys):
    changelog = "- `ext/gen.h`\n"  # ext/ is not in the tree: unresolved
    settled = CHANGELOG + '[[ignore]]\npattern = "ext/gen.h"\nreason = "built"\n'
    doc = _doc(_repo(tmp_path / "settled", {**TREE, "CHANGELOG.md": changelog, SETTINGS: settled}), capsys)
    assert doc["data"]["referenced_unscanned"][0]["counts"] == {"ok": 0, "unresolved": 1, "fail": 0, "total": 1, "ignored": 1}
    (stale,) = _findings(doc, "stale_unscanned")
    assert "(0 ok, 1 unresolved (1 ignored), 0 fail)" in stale["message"]
    open_doc = _doc(_repo(tmp_path / "open", {**TREE, "CHANGELOG.md": changelog, SETTINGS: CHANGELOG}), capsys)
    assert _findings(open_doc, "stale_unscanned") == []


def test_an_instruction_file_entry_is_never_stale(tmp_path, capsys):
    assert _findings(_doc(_repo(tmp_path, {**TREE, SETTINGS: VENDOR}), capsys), "stale_unscanned") == []


def test_a_listed_doc_with_a_bazel_command_is_counted_when_no_scanned_file_names_bazel(tmp_path, capsys):
    files = {"MODULE.bazel": 'module(name = "toy")\n', ".bazelrc": "build:dev --copt=-O2\n",
             "AGENTS.md": "See `CONTRIBUTING.md`.\n", "CONTRIBUTING.md": "Run `bazel build --config=dev`.\n"}
    data = _doc(_repo(tmp_path, files), capsys)["data"]
    assert data["referenced_unscanned"] == [
        {"file": "CONTRIBUTING.md", "named_by": ["AGENTS.md:1"], "counts": {"ok": 1, "unresolved": 0, "fail": 0, "total": 1}}]


def test_a_file_that_is_a_listed_doc_and_an_instruction_file_matches_once(tmp_path, capsys):
    files = {"AGENTS.md": "See `vendor/CLAUDE.md`.\n", "vendor/CLAUDE.md": "- `AGENTS.md`\n", SETTINGS: VENDOR}
    doc = _doc(_repo(tmp_path, files), capsys)
    (entry,) = doc["data"]["scan_config"]["unscanned"]
    assert entry["matched"] == ["vendor/CLAUDE.md"]
    (stale,) = _findings(doc, "stale_unscanned")
    assert "the doc now scans clean (1 ok, 0 unresolved, 0 fail)" in stale["message"]
    assert "  acknowledged in .github/dokimi/scan.toml, not scanned: vendor/CLAUDE.md" in _scan(tmp_path, capsys).splitlines()


def test_a_listed_doc_that_cannot_be_read_has_no_counts_and_stays_in_the_notice(tmp_path, capsys):
    root = _repo(tmp_path, {**TREE, "AGENTS.md": "Read `CHANGELOG.md`.\n"})
    (root / "CHANGELOG.md").write_bytes(b"# Changes\n\x00\n")
    (entry,) = _doc(root, capsys)["data"]["referenced_unscanned"]
    assert entry == {"file": "CHANGELOG.md", "named_by": ["AGENTS.md:1"]}
    assert "  named by the guidance, not scanned: CHANGELOG.md (AGENTS.md:1); list it under guidance.also_scan to check it" in (
        _scan(root, capsys).splitlines())


def test_a_report_of_another_shape_gives_no_acknowledgement_note_and_no_finding_for_a_bad_entry():
    from dokimi.commands._shared import acknowledged_note
    from dokimi.commands.repo_scan import _unscanned_findings

    assert acknowledged_note(["scan.toml"]) is None
    assert acknowledged_note({"source": "s.toml", "unscanned": ["x", {"matched": ["a.md"]}]}) == "acknowledged in s.toml, not scanned: a.md"
    findings = _unscanned_findings({"source": "s.toml", "unscanned": ["x", {"path": "a.md", "line": 3, "matched": []}]}, [])
    assert [(f["code"], f["line"]) for f in findings] == [("unused_unscanned", 3)]
