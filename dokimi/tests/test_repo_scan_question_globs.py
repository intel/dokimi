# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2238: a path span with a ``?`` is a glob claim, as one with a ``*`` is; a ``[`` stays no claim.

Contract: repo-evaluation-contract.md, section 8, "A span with a `?` is a path claim when it has the shape of one otherwise".
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest

from dokimi.repos.l0 import braces
from repo_eval_fixture import cli_parser
from tests.growth_timing import GROWTH_LIMIT, growth

MANIFEST = ".github/dokimi/repo.yaml"
TREE = {MANIFEST: "schema: repo_manifest.v1\nid: toy\nguidance: {instructions: all}\n", "ci/build.yml": "", "ci/lint1.yml": ""}
NESTED = "- Sources in `ci/`\n  - `lint?.yml`\n"


class Repo:
    def __init__(self, root: Path, capsys) -> None:
        self.root, self.capsys = root / "r", capsys

    def scan(self, files: dict[str, str], *extra: str) -> tuple[int, dict[str, dict]]:
        """Write ``files`` and run ``repo scan --fail-on fail``: the exit code and the claims by text."""
        for rel, text in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")
        args = cli_parser().parse_args(["repo", "scan", str(self.root), "--manifest", str(self.root / MANIFEST), "--json", "--fail-on", "fail", *extra])
        code = 0
        try:
            args.func(args)
        except SystemExit as stop:
            code = int(stop.code or 0)
        claims = json.loads(self.capsys.readouterr().out)["data"]["claims"]
        return code, {c["claim"]: c for c in claims}


@pytest.fixture
def repo(tmp_path, capsys) -> Repo:
    return Repo(tmp_path, capsys)


def test_a_question_mark_glob_is_judged_as_a_star_glob_is(repo):
    code, got = repo.scan({**TREE, "AGENTS.md": "`ci/lint?.yml` `ci/gone?.yml` `lint?.yml` `gone?.yml` `ci/{build,lin?1}.yml`\n"})
    assert {k: c["status"] for k, c in got.items()} == {
        "ci/lint?.yml": "ok", "ci/gone?.yml": "fail", "lint?.yml": "ok_basename", "gone?.yml": "unresolved", "ci/{build,lin?1}.yml": "ok"}
    assert code == 1 and got["ci/gone?.yml"]["why"] == "ci/ exists but nothing in it matches gone?.yml"
    assert got["ci/lint?.yml"]["matches"] == ["ci/lint1.yml"]


def test_a_question_mark_glob_under_a_directory_item_is_read_in_it(repo):
    assert repo.scan({**TREE, "AGENTS.md": NESTED})[1]["lint?.yml"]["why"] == "glob ci/lint?.yml -> e.g. ci/lint1.yml"
    (repo.root / "ci/lint1.yml").unlink()
    code, got = repo.scan({"other/lint2.yml": ""})
    assert (code, got["lint?.yml"]["status"]) == (1, "fail")
    assert got["lint?.yml"]["why"].startswith("ci/ exists but nothing in it matches lint?.yml; a bare glob in a list item")


def test_a_baseline_fails_a_question_mark_glob_whose_match_was_deleted(repo, tmp_path):
    base = str(tmp_path / "base.json")
    assert repo.scan({**TREE, "AGENTS.md": "`lint?.yml`\n"}, "--out", base)[0] == 0
    (repo.root / "ci/lint1.yml").unlink()
    code, got = repo.scan({}, "--baseline", base)
    assert (code, got["lint?.yml"]["status"], got["lint?.yml"]["matches"]) == (1, "fail_regressed", ["ci/lint1.yml"])


@pytest.mark.parametrize("span", [
    "a?", "colou?r", "https://x.org/a?b=c", "x.org/a?b=1.py", "/api/v1/items?limit=10", "^a/b?$", "(a|b)?/c.py", ".*?/x.py", "/.*?/",
    "cond ? a.py : b.py", "x[i]", "lint[1].yml", "ci/lint[1].yml"])
def test_a_question_a_url_a_regex_or_an_index_gives_no_claim(repo, span):
    assert repo.scan({**TREE, "AGENTS.md": f"Text `{span}` here.\n"}) == (0, {})


def test_a_bold_name_that_ends_in_a_question_mark_is_a_question_and_a_code_span_a_glob(repo):
    agents = "- **ci/build.yml?** - do we need it\n- **ci/lint?.yml** - the lint jobs\n\nSee `ci/*.yml?`.\n"
    _, got = repo.scan({**TREE, "AGENTS.md": agents, "ci/build.yml2": ""})
    assert {k: (c["line"], c["status"], c["matches"]) for k, c in got.items()} == {
        "ci/lint?.yml": (2, "ok", ["ci/lint1.yml"]), "ci/*.yml?": (4, "ok", ["ci/build.yml2"])}


def test_a_command_word_with_a_question_mark_is_a_glob(repo):
    agents = "```bash\npytest tests/test_?.py\npytest tests/gone_?.py\npip install -r reqs?.txt\n```\n"
    _, got = repo.scan({**TREE, "AGENTS.md": agents, "tests/test_1.py": "", "reqs1.txt": ""})
    assert {k: (c["kind"], c["status"], c.get("matches")) for k, c in got.items()} == {
        "tests/test_?.py": ("pytest_path", "ok", ["tests/test_1.py"]), "tests/gone_?.py": ("pytest_path", "fail", None),
        "reqs?.txt": ("path", "ok", ["reqs1.txt"])}


@pytest.mark.parametrize("unit", ["?", "{?", "{?,a}", "a?/"], ids=["marks", "unclosed braces", "closed braces", "segments"])
def test_the_shape_of_a_span_of_question_marks_is_read_in_linear_time(unit):
    ratio, result = growth(lambda k: partial(braces.pathlike, unit * k + "="), 200)
    assert ratio < GROWTH_LIMIT and result is False
