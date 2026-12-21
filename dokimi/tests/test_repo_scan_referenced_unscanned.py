# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1731: `repo scan` lists the tracked Markdown docs the guidance names and the scan does not read.

``referenced_unscanned`` comes from ``dokimi.repos.l0``, the console line from ``dokimi.commands._shared`` and
the ``report summary`` note from ``dokimi.commands.repo_scan``. It changes no count, status or exit code
(contract §8).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.artifacts import schema_errors
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: unscanned-doc-repro
source: {url: https://github.com/example/unscanned-doc-repro}
guidance:
  globs: ["**/AGENTS.md"]
"""
AGENTS = "### Notes\n\n- How CI builds and tests the package: see `ci/README.md`.\n"
CI_README = "### CI\n\n- `ci/build.sh` builds the package, and `ci/test_all.sh` runs the tests.\n"
IGNORE = '[[ignore]]\npattern = "docs/gone.md"\nkind = "path"\nreason = "generated"\n'
NO_CLAIMS = {"ok": 0, "unresolved": 0, "fail": 0, "total": 0}  # the counts of an empty doc (#1753)
ONE_CLAIM = "- see `AGENTS.md`\n"  # a doc with a claim stays in the console line, which leaves out one with none


def _repo(root: Path, files: dict[str, str], manifest: str = MANIFEST) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": manifest, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"),
                                      *flags])
    args.func(args)
    return capsys.readouterr().out


def _data(root: Path, capsys) -> dict:
    return json.loads(_scan(root, capsys, "--json"))["data"]


def _tree(extra: dict[str, str]) -> dict[str, str]:
    return {"AGENTS.md": AGENTS, "ci/README.md": CI_README, "ci/build.sh": "echo build\n", **extra}


def test_a_doc_the_guidance_names_is_listed_until_the_manifest_scans_it(tmp_path, capsys):
    root = _repo(tmp_path, _tree({}))
    data = _data(root, capsys)
    counts = {"ok": 1, "unresolved": 0, "fail": 1, "total": 2}  # what the doc gives, in no total of the report (#1753)
    assert data["referenced_unscanned"] == [{"file": "ci/README.md", "named_by": ["AGENTS.md:3"], "counts": counts}]
    assert data["counts"]["total"] == 1 and data["counts"]["ok"] == 1 and data["counts"]["fail"] == 0
    assert data["incomplete"] is False and data["warnings"] == []

    _repo(tmp_path, {}, MANIFEST + '  also_scan: ["ci/README.md"]\n')
    after = _data(root, capsys)
    assert after["referenced_unscanned"] == []
    assert after["counts"]["total"] == 3 and after["counts"]["fail"] == 1
    assert after["files"] == ["AGENTS.md", "ci/README.md"]
    assert after["by_file"]["ci/README.md"] == counts  # scanned as an also_scan doc, it gives what the list said


@pytest.mark.parametrize("files, listed", [
    ({"AGENTS.md": "- see `ci/build.sh`\n", "ci/build.sh": "echo build\n"}, []),  # not Markdown
    ({"AGENTS.md": "- see `sub/AGENTS.md`\n", "sub/AGENTS.md": "- `none`\n"}, []),  # matched by guidance.globs
    ({"AGENTS.md": "- see `ci/gone.md`\n", "ci/other.md": ""}, []),  # a fail claim
    ({"AGENTS.md": "- see `docs/gone.md`\n", "docs/other.md": "", ".dokimi/scan.toml": IGNORE}, []),  # ignored
    ({"AGENTS.md": "- see `guide.md`\n", "docs/guide.md": ""}, []),  # ok_basename: a guess
    ({"AGENTS.md": "- see `ci/README.md`\n", "ci/README.md": "- see `ci/deep.md`\n", "ci/deep.md": ""},
     ["ci/README.md"]),  # one hop: ci/deep.md is named only by an unscanned doc
])
def test_a_name_that_is_not_listed(tmp_path, capsys, files, listed):
    data = _data(_repo(tmp_path, files), capsys)
    assert [x["file"] for x in data["referenced_unscanned"]] == listed


def test_a_link_to_a_directory_is_not_a_doc(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "- see `guide.md`\n", "docs/README.md": ""})
    (root / "guide.md").symlink_to("docs", target_is_directory=True)
    assert _data(root, capsys)["referenced_unscanned"] == []


def test_a_doc_named_through_a_link_to_a_directory_is_listed_as_its_real_path(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "- see `alias/README.md`\n", "docs/README.md": ""})
    (root / "alias").symlink_to("docs", target_is_directory=True)
    assert _data(root, capsys)["referenced_unscanned"] == [
        {"file": "docs/README.md", "named_by": ["AGENTS.md:1"], "counts": NO_CLAIMS}]


def test_a_doc_scanned_through_a_link_in_also_scan_is_not_listed(tmp_path, capsys):
    files = {"AGENTS.md": "- see `docs/guide.md`\n", "docs/guide.md": "- `docs/gone.sh`\n"}
    root = _repo(tmp_path, files, MANIFEST + '  also_scan: ["SCAN.md"]\n')
    (root / "SCAN.md").symlink_to("docs/guide.md")
    data = _data(root, capsys)
    assert data["counts"]["total"] == 2 and data["counts"]["fail"] == 1
    assert data["referenced_unscanned"] == []


def test_a_doc_scanned_through_a_guidance_link_is_not_listed(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "- see `docs/main.md`\n", "docs/main.md": "- `none`\n"})
    (root / "sub").mkdir()
    (root / "sub/AGENTS.md").symlink_to("../docs/main.md")
    data = _data(root, capsys)
    assert data["files"] == ["AGENTS.md", "sub/AGENTS.md"]
    assert data["referenced_unscanned"] == []


def test_a_scanned_link_that_reaches_nothing_keeps_the_list(tmp_path, capsys):
    files = {"AGENTS.md": "- see `docs/a.md`\n", "docs/a.md": ""}
    root = _repo(tmp_path, files, MANIFEST + '  also_scan: ["SCAN.md"]\n')
    (root / "SCAN.md").symlink_to("nowhere.md")
    assert _data(root, capsys)["referenced_unscanned"] == [{"file": "docs/a.md", "named_by": ["AGENTS.md:1"], "counts": NO_CLAIMS}]


def test_the_text_output_has_one_line_for_one_file(tmp_path, capsys):
    out = _scan(_repo(tmp_path, _tree({})), capsys)
    lines = out.splitlines()
    assert lines[1].startswith("  claims: 1 (ok 1,")
    assert lines[2] == "  settings: none (defaults)"  # the line of #1858 comes first
    assert lines[3] == ("  named by the guidance, not scanned: ci/README.md (AGENTS.md:3); "
                        "list it under guidance.also_scan to check it")


def test_the_text_output_names_two_files_and_caps_the_claims_per_file(tmp_path, capsys):
    agents = "- `ci/README.md`\n- `CONTRIBUTING.md`\n- `ci/README.md`\n- `ci/README.md`\n- `ci/README.md`\n"
    out = _scan(_repo(tmp_path, {"AGENTS.md": agents, "ci/README.md": ONE_CLAIM, "CONTRIBUTING.md": ONE_CLAIM}), capsys)
    assert ("  named by the guidance, not scanned: CONTRIBUTING.md (AGENTS.md:2), "
            "ci/README.md (AGENTS.md:1, AGENTS.md:3, AGENTS.md:4, ...); "
            "list them under guidance.also_scan to check them") in out.splitlines()


def test_three_claims_of_a_file_are_all_printed(tmp_path, capsys):
    files = {"AGENTS.md": "- `ci/README.md`\n- `ci/README.md`\n- `ci/README.md`\n", "ci/README.md": ONE_CLAIM}
    assert ("  named by the guidance, not scanned: ci/README.md (AGENTS.md:1, AGENTS.md:2, AGENTS.md:3); "
            "list it under guidance.also_scan to check it") in _scan(_repo(tmp_path, files), capsys).splitlines()


def test_a_line_that_names_a_doc_twice_is_one_claim_line(tmp_path, capsys):
    files = {"AGENTS.md": "- `ci/README.md` and `ci/README.md`\n", "ci/README.md": ""}
    assert _data(_repo(tmp_path, files), capsys)["referenced_unscanned"] == [
        {"file": "ci/README.md", "named_by": ["AGENTS.md:1"], "counts": NO_CLAIMS}]


def test_the_list_does_not_change_the_gate(tmp_path, capsys):
    root = _repo(tmp_path, _tree({}))
    doc = json.loads(_scan(root, capsys, "--json", "--fail-on", "fail"))
    assert doc["data"]["referenced_unscanned"] and doc["data"]["counts"]["fail"] == 0
    assert doc["data"]["incomplete"] is False


def test_a_report_with_the_list_validates_and_a_malformed_list_does_not(tmp_path, capsys):
    data = _data(_repo(tmp_path, _tree({})), capsys)
    assert schema_errors("repo_readiness.v1", data) == []
    del data["referenced_unscanned"]
    assert schema_errors("repo_readiness.v1", data) == []
    data["referenced_unscanned"] = [{"file": "ci/README.md"}]
    assert schema_errors("repo_readiness.v1", data) != []


def test_report_summary_shows_the_list_as_an_info_note(tmp_path, capsys):
    scan = tmp_path / "scan.json"
    scan.write_text(_scan(_repo(tmp_path / "repo", _tree({})), capsys, "--json"), encoding="utf-8")
    by_subject = {s["subject"]: s["findings"] for s in json.loads(scan.read_text(encoding="utf-8"))["subjects"]}
    assert by_subject["AGENTS.md"] == []
    (found,) = [f for f in by_subject["unscanned-doc-repro"] if f["code"] != "settings"]
    assert (found["level"], found["code"], Path(found["file"]).parts[-3:]) == ("info", "referenced-unscanned", (".github", "dokimi", "repo.yaml"))
    note = render(summarize([str(scan)]), "annotations")
    assert "::notice" in note and "named by the guidance, not scanned: ci/README.md (AGENTS.md:3)" in note
    assert "::warning" not in note and "::error" not in note
