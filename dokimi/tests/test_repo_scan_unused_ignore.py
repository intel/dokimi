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

import pytest

from dokimi.cli_output import envelope
from dokimi.commands.repo_scan import scan_subjects
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.report.summary import render, summarize
from repo_eval_fixture import cli_parser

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
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / MANIFEST), "--fail-on", "fail",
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
    assert [(s["subject"], f["level"]) for s in doc["subjects"] for f in s["findings"] if f["code"] != "settings"] == [
        ("ignore-repro", "info")] * 2  # the `settings` finding of #1858 is no notice about an entry
    assert code == 0 and doc["data"]["warnings"] == [] and doc["data"]["incomplete"] is False
    assert [i["hits"] for i in doc["data"]["scan_config"]["ignore"]] == [0, 0]


def test_the_annotation_is_a_notice_at_the_entry_line(tmp_path, capsys):
    # contract: "an unused or redundant `[[ignore]]` entry is an `info` finding" (a `::notice` annotation)
    _, doc = _scan(capsys, tmp_path, TREE, ENTRY.format("numpy_helper"))
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
    lines = render(summarize([str(tmp_path / "out")]), "annotations").splitlines()
    assert [line for line in lines if "unused_ignore" in line] == [
        "::notice file=.dokimi/scan.toml,line=1,title=repo scan unused_ignore::ignore-repro: "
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
    (subject,) = _repository(old)
    assert [(f["code"], f["file"], f["line"]) for f in subject["findings"] if f["code"] != "settings"] == [
        ("unused_ignore", ".dokimi/scan.toml", None)]
    (tmp_path / "scan.json").write_text(json.dumps(envelope("repo scan", subjects=[subject])), encoding="utf-8")
    assert "unused_ignore" in render(summarize([str(tmp_path / "scan.json")]), "annotations")


def test_an_inline_ignore_list_gets_the_notice_without_a_line(tmp_path, capsys):
    # contract: "no line when the file's headers do not map one to one to its entries"
    toml = 'ignore = [{pattern = "gone_*", reason = "r"}]\n'
    _, doc = _scan(capsys, tmp_path, TREE, toml)
    assert [(f, ln) for f, ln, _ in _notices(doc, "unused_ignore")] == [(".dokimi/scan.toml", None)]


def _lines(text: str) -> list[int | None]:
    config = parse_config(text)
    assert config.errors == ()
    return [ignore.line for ignore in config.ignore]


def test_a_header_inside_a_multiline_string_is_not_an_entry_line():
    # contract: "no line when the file's headers do not map one to one to its entries"
    inline = 'ignore = [{pattern = "gone_*", reason = """\n[[ignore]]\n"""}]\n'
    assert _lines(inline) == [None]
    literal = "ignore = [{pattern = 'gone_*', reason = '''\n[[ignore]]\n'''}]\n"
    assert _lines(literal) == [None]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85"])  # the other characters str.splitlines splits on are controls that TOML refuses
def test_a_line_separator_inside_a_string_does_not_make_a_header_or_shift_a_line(separator):
    # contract: "no line when the file's headers do not map one to one to its entries"
    hidden = f'ignore = [{{pattern = "gone_*", reason = "a{separator}[[ignore]]{separator}b"}}]\n'
    assert _lines(hidden) == [None]
    shifted = f'[[ignore]]\npattern = "a_*"\nreason = "x{separator}y"\n\n[[ignore]]\npattern = "b_*"\nreason = "r"\n'
    assert _lines(shifted) == [1, 5]
    crlf = shifted.replace("\n", "\r\n")
    assert _lines(crlf) == [1, 5]


def test_a_header_after_a_multiline_string_keeps_its_line():
    # contract: the line of the entry's own header, with a string that spans lines before and inside it
    text = ('# """ in a comment opens nothing\n[[ignore]]\npattern = "a_*"\nreason = """one\n[[ignore]]\ntwo \\""" still in"""\n'
            "\n[[ignore]]\npattern = 'b_*' # 'quote\nreason = \"say \\\"hi\\\"\"\n")
    assert _lines(text) == [2, 8]
    quoted = '[[ignore]]\npattern = "a_*"\nreason = "\\" \'\'\'"\n\n[[ignore]]\npattern = "b_*"\nreason = "r"\n'
    assert _lines(quoted) == [1, 5]  # the escaped quote does not end the string, so the ''' in it opens nothing


def test_a_header_inside_a_multiline_string_is_found_after_each_kind_of_string_end():
    # contract: "no line when the file's headers do not map one to one to its entries"
    hidden = '"""\n[[ignore]]\n"""}]\n'
    assert _lines('ignore = [{pattern = "a_*", reason = ' + hidden) == [None]
    assert _lines('ignore = [{pattern = "a\\"", reason = ' + hidden) == [None]
    assert _lines("ignore = [{pattern = 'a\\', reason = " + hidden) == [None]
    entry = '[[ignore]]\npattern = "p"\nreason = {}\n[[ignore]]\npattern = "q"\nreason = "r"\n'
    assert _lines(entry.format('"""r\\""""')) == [1, 4]  # the quote before the closing """ is escaped
    assert _lines(entry.format("'''r\\'''")) == [1, 4]  # a literal string has no escapes: \ then ''' closes it
    assert _lines(entry.format('"""r"""#"""')) == [1, 4]  # the # after the closing """ starts a comment
    assert _lines(entry.format('"r"#"""')) == [1, 4]  # so does the one right after a one-line string
    assert _lines(entry.format('"""\nr\n"""')) == [1, 6]  # a closing """ in the first column ends the string


def _claim(name: str, gitignore: str | None) -> dict[str, Any]:
    return {"kind": "path", "claim": name, "status": "unresolved", "why": "missing", "gitignore": gitignore}


def _block(claims: list[dict[str, Any]], toml: str) -> list[dict[str, Any]]:
    return apply_config(claims, parse_config('gitignored = "ignore"\n' + toml), [])["ignore"]


def test_an_entry_records_redundant_and_the_first_gitignore_rule_of_its_claims():
    # contract: `scan_config.ignore[]` adds `line`, `redundant` and `gitignore` to `hits`
    entry = '[[ignore]]\nkind = "path"\npattern = "{}"\nreason = "r"\n'
    toml = entry.format("a/*") + entry.format("b/*") + entry.format("c/*") + entry.format("nothing")
    claims = [_claim("a/1", ".gitignore:1 (`a/`)"), _claim("a/2", ".gitignore:2 (`a2/`)"), _claim("b/1", ".gitignore:3"),
              _claim("b/2", None), _claim("c/1", None)]
    block = _block(claims, toml)
    assert [(i["hits"], i["redundant"], i["gitignore"]) for i in block] == [
        (2, True, ".gitignore:1 (`a/`)"), (2, False, None), (1, False, None), (0, False, None)]
    assert [i["line"] for i in block] == [2, 6, 10, 14]  # the gitignored line comes first


def _repository(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The subjects after the guidance file's: the notices are the repository's, never the guidance file's (#1741)."""
    guide, *rest = scan_subjects(payload)
    assert guide == {"subject": "AGENTS.md", "verdict": None, "findings": []}
    assert [s["subject"] for s in rest] in ([], ["repository"])
    return rest


def _subject_findings(scan_config: object) -> list[tuple[str, str | None, int | None]]:
    subjects = _repository({"files": ["AGENTS.md"], "claims": [], "scan_config": scan_config})
    return [(f["code"], f["file"], f["line"]) for s in subjects for f in s["findings"] if f["code"] != "settings"]


def test_scan_settings_without_a_source_file_get_no_notice():
    # contract: the notice names the settings file, so settings read from no file have none
    unused = [{"pattern": "a_*", "kind": None, "reason": "r", "hits": 0}]
    assert _subject_findings({"source": None, "ignore": unused}) == []
    assert _subject_findings({"ignore": unused}) == []
    assert _subject_findings("not a block") == []
    assert _subject_findings({"source": ".dokimi/scan.toml", "ignore": None}) == []


def test_an_entry_of_a_wrong_shape_is_skipped_and_a_bad_line_is_left_out():
    # contract: "no line when ..." and an older report's entry is read as it is
    entries = ["not a table", {"pattern": "a_*", "reason": "r", "hits": 0, "line": 0},
               {"pattern": "b_*", "reason": "r", "hits": 0, "line": True},
               {"pattern": "c_*", "reason": "r", "hits": 0, "line": "3"},
               {"pattern": "d_*", "reason": "r", "hits": 0, "line": 4},
               {"pattern": "e_*", "reason": "r", "hits": 1, "redundant": False, "line": 5}]
    assert _subject_findings({"source": ".dokimi/scan.toml", "ignore": entries}) == [
        ("unused_ignore", ".dokimi/scan.toml", ln) for ln in (None, None, None, 4)]


def test_a_redundant_entry_is_a_notice_that_names_the_rule():
    # contract: "an entry whose matched claims that setting would all settle anyway is an `info` finding `redundant_ignore`"
    entry = {"pattern": "a/*", "kind": "path", "reason": "r", "hits": 2, "redundant": True, "gitignore": ".gitignore:1", "line": 3}
    (subject,) = _repository({"files": ["AGENTS.md"], "claims": [], "scan_config": {"source": "s.toml", "ignore": [entry]}})
    assert [(f["code"], f["line"], f["message"]) for f in subject["findings"] if f["code"] != "settings"] == [(
        "redundant_ignore", 3, '[[ignore]] `a/*` (kind path) only matches claims that gitignored = "ignore" settles '
                               "(.gitignore:1); remove it")]
