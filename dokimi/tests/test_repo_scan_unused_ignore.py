# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1716: an ``[[ignore]]`` entry of ``.dokimi/scan.toml`` that matches no claim, or only claims
``gitignored = "ignore"`` settles anyway, is an ``info`` finding at its ``[[ignore]]`` header.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the ``.dokimi/scan.toml`` entry.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.cli import build_parser
from dokimi.cli_output import envelope
from dokimi.commands.repo_scan import scan_subjects
from dokimi.report.summary import render, summarize

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: ignore-repro\nsource: {url: https://github.com/example/ignore-repro}\n"
                 "guidance:\n  globs: [\"**/AGENTS.md\"]\n")
GUIDANCE ="# Notes\n\n- Build with `scripts/build.sh`.\n"
TREE = {"scripts/build.sh": "echo hi\n", "AGENTS.md": GUIDANCE}
ENTRY = '[[ignore]]\nkind = "identifier"\npattern = "{}"\nreason = "sibling package"\n'
GITIGNORED = {".gitignore": ".asv/\n", "scripts/build.sh": "echo hi\n",
              "AGENTS.md": GUIDANCE + "- Results go to `.asv/`.\n- The old script is `scripts/old.sh`.\n"}
ASV = '[[ignore]]\nkind = "path"\npattern = ".asv/"\nreason = "asv results"\n'


def _scan(capsys, root: Path, files: dict[str, str], scan_toml: str) -> tuple[int, dict[str, Any]]:
    for rel, text in {**files, ".dokimi/scan.toml": scan_toml, MANIFEST: MANIFEST_TEXT}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / MANIFEST), "--fail-on", "fail",
                                      "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _notices(doc: dict[str, Any], code: str) -> list[tuple[str | None, int | None, str]]:
    return [(f["file"], f["line"], f["message"]) for s in doc["subjects"] for f in s["findings"] if f["code"] == code]


def test_an_entry_that_matches_no_claim_is_an_info_finding_at_its_header(tmp_path, capsys):
    # contract: "An `[[ignore]]` entry that matched no claim is an `info` finding `unused_ignore`"
    toml = "# settings\n" + ENTRY.format("numpy_helper") + "\n" + ENTRY.format("PyBUF_*")
    code, doc = _scan(capsys, tmp_path, TREE, toml)
    assert _notices(doc, "unused_ignore") == [
        (".dokimi/scan.toml", 2, "[[ignore]] `numpy_helper` (kind identifier) matched no claim; remove it or fix its pattern"),
        (".dokimi/scan.toml", 7, "[[ignore]] `PyBUF_*` (kind identifier) matched no claim; remove it or fix its pattern")]
    assert [f["level"] for s in doc["subjects"] for f in s["findings"]] == ["info", "info"]
    assert code == 0 and doc["data"]["warnings"] == [] and doc["data"]["incomplete"] is False
    assert [i["hits"] for i in doc["data"]["scan_config"]["ignore"]] == [0, 0]


def test_the_annotation_is_a_notice_at_the_entry_line(tmp_path, capsys):
    # contract: "an unused or redundant `[[ignore]]` entry is an `info` finding" (a `::notice` annotation)
    _, doc = _scan(capsys, tmp_path, TREE, ENTRY.format("numpy_helper"))
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    lines = render(summarize([str(tmp_path / "out")]), "annotations").splitlines()
    assert [line for line in lines if "unused_ignore" in line] == [
        "::notice file=.dokimi/scan.toml,line=1,title=repo scan unused_ignore::AGENTS.md: "
        "[[ignore]] `numpy_helper` (kind identifier) matched no claim; remove it or fix its pattern"]


def test_an_entry_that_matches_a_claim_gets_no_notice(tmp_path, capsys):
    # contract: "An `[[ignore]]` entry that matched no claim is an `info` finding" and only that one
    toml = ENTRY.format("sibling_*")
    code, doc = _scan(capsys, tmp_path, {**TREE, "AGENTS.md": GUIDANCE + "- Uses `sibling_pkg`.\n"}, toml)
    assert doc["data"]["scan_config"]["ignore"][0]["hits"] == 1
    assert _notices(doc, "unused_ignore") == [] and _notices(doc, "redundant_ignore") == []
    assert code == 0


def test_an_entry_gitignored_ignore_settles_anyway_is_redundant(tmp_path, capsys):
    # contract: "with `gitignored = \"ignore\"` an entry whose matched claims that setting would all settle anyway is an `info` finding `redundant_ignore`"
    _, doc = _scan(capsys, tmp_path, GITIGNORED, 'gitignored = "ignore"\n\n' + ASV)
    assert _notices(doc, "redundant_ignore") == [
        (".dokimi/scan.toml", 3, "[[ignore]] `.asv/` (kind path) only matches claims that gitignored = \"ignore\" settles "
                                  "(.gitignore:1 (`.asv/`)); remove it")]
    assert _notices(doc, "unused_ignore") == []
    assert doc["data"]["scan_config"]["ignore"][0]["hits"] == 1 and doc["data"]["scan_config"]["gitignored_hits"] == 0


def test_the_same_entry_with_the_default_gitignored_is_needed(tmp_path, capsys):
    # contract: "with `gitignored = \"ignore\"`" only: the default leaves the claim unresolved, so the entry is needed
    _, doc = _scan(capsys, tmp_path, GITIGNORED, ASV)
    assert _notices(doc, "redundant_ignore") == [] and _notices(doc, "unused_ignore") == []


def test_an_entry_that_also_matches_a_claim_no_gitignore_rule_covers_is_needed(tmp_path, capsys):
    # contract: "an entry whose matched claims that setting would all settle anyway": one other claim makes it needed
    toml = 'gitignored = "ignore"\n[[ignore]]\nkind = "path"\npattern = "*"\nreason = "all paths"\n'
    _, doc = _scan(capsys, tmp_path, GITIGNORED, toml)
    assert doc["data"]["scan_config"]["ignore"][0]["hits"] >= 2
    assert _notices(doc, "redundant_ignore") == [] and _notices(doc, "unused_ignore") == []


def test_a_report_written_before_the_notice_still_summarises_with_no_line(tmp_path):
    # contract: `scan_config.ignore[]` adds `line`, `redundant` and `gitignore` to `hits`: an older report lacks them
    old = {"files": ["AGENTS.md"], "claims": [], "scan_config": {"source": ".dokimi/scan.toml", "ignore": [
        {"pattern": "a_*", "kind": None, "reason": "r", "hits": 1}, {"pattern": "b_*", "kind": None, "reason": "r", "hits": 0}]}}
    (subject,) = scan_subjects(old)
    assert [(f["code"], f["file"], f["line"]) for f in subject["findings"]] == [("unused_ignore", ".dokimi/scan.toml", None)]
    (tmp_path / "scan.json").write_text(json.dumps(envelope("repo scan", subjects=[subject])), encoding="utf-8")
    assert "unused_ignore" in render(summarize([str(tmp_path / "scan.json")]), "annotations")


def test_an_inline_ignore_list_gets_the_notice_without_a_line(tmp_path, capsys):
    # contract: "no line when the file's headers do not map one to one to its entries"
    toml = 'ignore = [{pattern = "gone_*", reason = "r"}]\n'
    _, doc = _scan(capsys, tmp_path, TREE, toml)
    assert [(f, ln) for f, ln, _ in _notices(doc, "unused_ignore")] == [(".dokimi/scan.toml", None)]
