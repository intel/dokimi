# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1885: an ``[[ignore]]`` entry that ``generated = "ignore"`` or ``dependencies = "ignore"`` settles anyway is
``redundant`` too, with the setting and its rule in ``settled_by``, as for ``gitignored = "ignore"``.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the ``redundant_ignore`` paragraph of the
``scan.toml`` bullet of §8.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.commands.repo_scan import scan_subjects
from dokimi.repos.l0.config import apply_config, parse_config
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
MANIFEST_TEXT = ("schema: repo_manifest.v1\nid: redundant-repro\nsource: {url: https://github.com/example/redundant-repro}\n"
                 "guidance:\n  globs: [\"AGENTS.md\"]\n")
TREE = {
    ".gitignore": ".asv/\n",
    "pyproject.toml": '[project]\nname = "redundant-repro"\nversion = "0"\ndependencies = ["numpy"]\n',
    "meson.build": "project('redundant-repro', 'c')\ncustom_target('gen', output: 'gen.h', command: ['true'])\n",
    "AGENTS.md": "### Notes\n\n- Results under `.asv/` are local artifacts.\n- The tests adapt `numpy/random/tests`.\n"
                 "- The build writes `gen.h`.\n",
}
SETTINGS = 'gitignored = "ignore"\ngenerated = "ignore"\ndependencies = "ignore"\n'
ENTRY = '\n[[ignore]]\nkind = "path"\npattern = "{}"\nreason = "{}"\n'
ENTRIES = ENTRY.format(".asv/", "asv results") + ENTRY.format("gen.h", "written by the build") \
    + ENTRY.format("numpy/random/tests", "NumPy's tests")
GITIGNORE_RULE = ".gitignore:1 (`.asv/`)"
BUILD_RULE = "meson.build:2 (`custom_target` `gen`)"


def _scan(capsys, root: Path, scan_toml: str, files: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    for rel, text in {**(files or TREE), ".github/dokimi/scan.toml": scan_toml, MANIFEST: MANIFEST_TEXT}.items():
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


def _notices(doc: dict[str, Any]) -> list[tuple[int | None, str]]:
    return [(f["line"], f["message"]) for s in doc["subjects"] for f in s["findings"] if f["code"] == "redundant_ignore"]


def _entries(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return doc["data"]["scan_config"]["ignore"]


def test_an_entry_that_each_setting_settles_is_redundant_with_its_setting_and_rule(tmp_path, capsys):
    # contract: "an entry whose matched claims those settings would all settle anyway is an `info` finding `redundant_ignore`"
    _, doc = _scan(capsys, tmp_path, SETTINGS + ENTRIES)
    block = _entries(doc)
    assert [(e["pattern"], e["hits"], e["redundant"]) for e in block] == [
        (".asv/", 1, True), ("gen.h", 1, True), ("numpy/random/tests", 1, True)]
    assert [e["settled_by"]["setting"] for e in block] == ["gitignored", "generated", "dependencies"]
    assert [e["settled_by"]["rule"] for e in block][:2] == [GITIGNORE_RULE, BUILD_RULE]
    assert block[2]["settled_by"]["rule"].startswith("numpy (pyproject.toml")
    assert [e["gitignore"] for e in block] == [GITIGNORE_RULE, None, None]  # `gitignore` keeps its meaning
    notices = _notices(doc)
    assert [line for line, _ in notices] == [5, 10, 15]
    assert [m for _, m in notices][:2] == [
        f'[[ignore]] `.asv/` (kind path) only matches claims that gitignored = "ignore" settles ({GITIGNORE_RULE}); remove it',
        f'[[ignore]] `gen.h` (kind path) only matches claims that generated = "ignore" settles ({BUILD_RULE}); remove it']
    assert notices[2][1] == (f'[[ignore]] `numpy/random/tests` (kind path) only matches claims that dependencies = "ignore" '
                             f'settles ({block[2]["settled_by"]["rule"]}); remove it')


def test_an_entry_stays_first_so_no_status_count_or_hit_changes(tmp_path, capsys):
    # contract: "An entry still applies first, so the claim stays its own and `*_hits` do not count it"
    with_entries = _scan(capsys, tmp_path / "a", SETTINGS + ENTRIES)
    without = _scan(capsys, tmp_path / "b", SETTINGS)
    (code, doc), (plain_code, plain) = with_entries, without
    assert code == plain_code == 0
    assert doc["data"]["counts"] == plain["data"]["counts"]
    assert [c["status"] for c in doc["data"]["claims"]] == [c["status"] for c in plain["data"]["claims"]] == ["unresolved_ignored"] * 3
    config, plain_config = doc["data"]["scan_config"], plain["data"]["scan_config"]
    assert [config[f"{s}_hits"] for s in ("gitignored", "generated", "dependencies")] == [0, 0, 0]
    assert [plain_config[f"{s}_hits"] for s in ("gitignored", "generated", "dependencies")] == [1, 1, 1]
    assert all(c["why"].startswith("ignored by .github/dokimi/scan.toml (`") for c in doc["data"]["claims"])


def test_with_the_settings_off_an_entry_is_needed_and_has_no_settled_by(tmp_path, capsys):
    # contract: "an entry whose matched claims those settings would all settle anyway": off, nothing settles them
    _, doc = _scan(capsys, tmp_path, ENTRIES)
    assert [(e["redundant"], e["settled_by"]) for e in _entries(doc)] == [(False, None)] * 3
    assert _notices(doc) == []


def test_only_a_setting_that_is_on_makes_its_entry_redundant(tmp_path, capsys):
    # contract: "with `gitignored = "ignore"`, `generated = "ignore"` or `dependencies = "ignore"` an entry ..."
    _, doc = _scan(capsys, tmp_path, 'generated = "ignore"\n' + ENTRIES)
    assert [(e["pattern"], e["redundant"]) for e in _entries(doc)] == [
        (".asv/", False), ("gen.h", True), ("numpy/random/tests", False)]
    assert [m for _, m in _notices(doc)] == [
        f'[[ignore]] `gen.h` (kind path) only matches claims that generated = "ignore" settles ({BUILD_RULE}); remove it']


def _claim(name: str, **rules: Any) -> dict[str, Any]:
    return {"kind": "path", "claim": name, "status": "unresolved", "why": "missing", **rules}


def _block(claims: list[dict[str, Any]], toml: str) -> list[dict[str, Any]]:
    return apply_config(claims, parse_config(SETTINGS + toml), [])["ignore"]


def test_an_entry_that_also_matches_a_claim_no_setting_settles_stays_needed():
    # contract: "an entry whose matched claims those settings would all settle anyway": one other claim makes it needed
    entry = ENTRY.format("out/*", "r")
    block = _block([_claim("out/gen.h", generated=BUILD_RULE), _claim("out/other")], entry)
    assert [(e["hits"], e["redundant"], e["settled_by"]) for e in block] == [(2, False, None)]


def test_an_entry_whose_matches_mix_two_settings_is_redundant_with_the_first_ones():
    # contract: "an entry whose matches are settled by different settings is still redundant and names the first one's"
    entry = ENTRY.format("out/*", "r")
    def claims() -> list[dict[str, Any]]:
        return [_claim("out/gen.h", generated=BUILD_RULE), _claim("out/old", gitignore=GITIGNORE_RULE)]

    (block,) = _block(claims(), entry)
    assert (block["redundant"], block["settled_by"], block["gitignore"]) == (
        True, {"setting": "generated", "rule": BUILD_RULE}, GITIGNORE_RULE)
    (flipped,) = _block(claims()[::-1], entry)
    assert flipped["settled_by"] == {"setting": "gitignored", "rule": GITIGNORE_RULE}


def test_a_claim_two_rules_cover_is_named_by_the_first_setting_in_the_order():
    # contract: "by the order `gitignored`, `generated`, `dependencies`"
    entry = ENTRY.format("out/*", "r")
    def claim() -> dict[str, Any]:
        return _claim("out/x", gitignore=GITIGNORE_RULE, generated=BUILD_RULE,
                      dependency={"name": "numpy", "source": "pyproject.toml"})

    assert _block([claim()], entry)[0]["settled_by"] == {"setting": "gitignored", "rule": GITIGNORE_RULE}
    both = apply_config([claim()], parse_config('generated = "ignore"\ndependencies = "ignore"\n' + entry), [])["ignore"]
    assert both[0]["settled_by"] == {"setting": "generated", "rule": BUILD_RULE}
    dep = apply_config([claim()], parse_config('dependencies = "ignore"\n' + entry), [])["ignore"]
    assert dep[0]["settled_by"] == {"setting": "dependencies", "rule": "numpy (pyproject.toml)"}


def _repository(scan_config: dict[str, Any]) -> list[dict[str, Any]]:
    (guide, repo) = scan_subjects({"files": ["AGENTS.md"], "claims": [], "scan_config": scan_config})
    assert guide["findings"] == []
    return [f for f in repo["findings"] if f["code"] == "redundant_ignore"]


def test_a_report_with_only_the_gitignore_field_still_reads_as_gitignored():
    # contract: `scan_config.ignore[]` adds `settled_by` to `gitignore`: a report written before it has only `gitignore`
    entry = {"pattern": "a/*", "kind": "path", "reason": "r", "hits": 2, "redundant": True, "gitignore": ".gitignore:1", "line": 3}
    (notice,) = _repository({"source": "s.toml", "ignore": [entry]})
    assert notice["message"] == ('[[ignore]] `a/*` (kind path) only matches claims that gitignored = "ignore" settles '
                                 "(.gitignore:1); remove it")
    for odd in (None, "generated", {"rule": "x"}, {"setting": 3, "rule": "x"}):
        (notice,) = _repository({"source": "s.toml", "ignore": [{**entry, "settled_by": odd}]})
        assert 'gitignored = "ignore" settles (.gitignore:1)' in notice["message"]


def test_a_settled_by_names_the_setting_in_the_notice():
    # contract: "`redundant_ignore`, whose message names the setting and its rule"
    entry = {"pattern": "g.h", "kind": "path", "reason": "r", "hits": 1, "redundant": True, "gitignore": None, "line": 2,
             "settled_by": {"setting": "generated", "rule": "meson.build:2"}}
    (notice,) = _repository({"source": "s.toml", "ignore": [entry]})
    assert notice["message"] == '[[ignore]] `g.h` (kind path) only matches claims that generated = "ignore" settles (meson.build:2); remove it'
