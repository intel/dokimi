# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2130: ``pkg/{a, b}.py`` is the path claim ``pkg/{a,b}.py`` is, with its text as written.

Contract: repo-evaluation-contract.md, section 8, "Blanks (spaces and tabs) after the `{` or a `,` and before a `,` or the `}`".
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
TREE = {MANIFEST: "schema: repo_manifest.v1\nid: toy\nguidance: {instructions: all}\n",
        ".github/dokimi/scan.toml": 'identifiers = "fail"\n', "pkg/__init__.py": "", "pkg/a.py": ""}


def _scan(root: Path, capsys, agents: str, files: dict[str, str] | None = None) -> tuple[int, dict[str, tuple[str, str, str]]]:
    """The exit code of ``repo scan --fail-on fail`` and its claims by text: ``(kind, status, why)``."""
    for rel, text in {**TREE, "AGENTS.md": agents, **(files or {})}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json", "--fail-on", "fail"])
    code = 0
    try:
        args.func(args)
    except SystemExit as stop:
        code = int(stop.code or 0)
    claims = json.loads(capsys.readouterr().out)["data"]["claims"]
    return code, {c["claim"]: (c["kind"], c["status"], c["why"]) for c in claims}


@pytest.mark.parametrize("span", ["pkg/{a,b}.py", "pkg/{a, b}.py", "pkg/{ a, b }.py", "pkg/{a ,b}.py", "pkg/{a,\tb}.py", "pkg/{a, {b, a} }.py"])
def test_a_path_brace_with_blanks_fails_on_the_missing_alternative_and_is_ok_with_it(tmp_path, capsys, span):
    agents = f"Sources: `{span}`.\n"
    assert _scan(tmp_path, capsys, agents) == (1, {span: ("path", "fail", "pkg/b.py: pkg/ exists but pkg/b.py does not")})
    assert _scan(tmp_path, capsys, agents, {"pkg/b.py": ""}) == (0, {span: ("path", "ok", "pkg/a.py")})


def test_a_brace_of_filenames_or_of_directories_with_blanks_is_a_claim(tmp_path, capsys):
    files = {"a.py": "", "b.py": "", "src/x.c": "", "tests/x.c": ""}
    _, got = _scan(tmp_path, capsys, "`{a.py, b.py}` `{src, tests}/` `{src, gone}/`\n", files)
    assert {k: v[:2] for k, v in got.items()} == {
        "{a.py, b.py}": ("path", "ok"), "{src, tests}/": ("path", "ok"), "{src, gone}/": ("path", "unresolved")}


@pytest.mark.parametrize("span", ["pkg/a, b.py", "src {a, b}.py", "pkg/{a, b} .py", "pkg/{a b}.py", "a/{b, c", "{a, b}", "{x: 1, y/z}",
                                  "pkg/{a,{b,c} d}.py", "pkg/{a,d {b,c}}.py"])
def test_a_blank_outside_a_brace_or_in_a_name_leaves_no_path_claim(tmp_path, capsys, span):
    _, got = _scan(tmp_path, capsys, f"Text `{span}` here.\n")
    assert [k for k, v in got.items() if v[0] == "path"] == []


def test_an_ignore_pattern_is_matched_against_the_span_as_written(tmp_path, capsys):
    toml = '[[ignore]]\npattern = "pkg/{a, b}.py"\nreason = "written by a tool"\n'
    code, got = _scan(tmp_path, capsys, "`pkg/{a, b}.py` `pkg/{a,b}.py`\n", {".github/dokimi/scan.toml": toml})
    assert {k: v[1] for k, v in got.items()} == {"pkg/{a, b}.py": "unresolved_ignored", "pkg/{a,b}.py": "fail"}
    assert code == 1


def test_a_missing_configuration_file_of_a_brace_with_blanks_fails_as_each_path_alone(tmp_path, capsys):
    _, got = _scan(tmp_path, capsys, "`conf/{app, db}.yaml`\n")
    assert got == {"conf/{app, db}.yaml": ("path", "fail", "conf/app.yaml: conf/app.yaml does not exist")}


def test_a_bold_brace_with_blanks_at_the_head_of_an_item_is_a_claim(tmp_path, capsys):
    agents = "- **pkg/build.{sh, bat}** - the build\n- **pkg/a, b.py** - two modules\n"
    _, got = _scan(tmp_path, capsys, agents, {"pkg/build.sh": ""})
    assert got == {"pkg/build.{sh, bat}": ("path", "fail", "pkg/build.bat: pkg/ exists but pkg/build.bat does not")}


def test_a_quoted_command_word_reads_every_alternative_of_a_brace_with_blanks(tmp_path, capsys):
    agents = '```bash\npytest "tests/test_{a, b}.py::test_x"\npython "pkg/{a, d}.py"\n```\n'
    files = {"tests/test_a.py": "def test_x(): pass\n", "tests/test_b.py": "def test_y(): pass\n", "pkg/d.py/x.txt": ""}
    _, got = _scan(tmp_path, capsys, agents, files)
    assert got["tests/test_{a, b}.py::test_x"] == ("pytest_node", "fail", "not defined in tests/test_b.py")
    assert got["pkg/{a, d}.py"] == ("script_path", "fail", "pkg/d.py is a directory, not a file the command runs")


@pytest.mark.parametrize("unit", [" ", "{a, ", "{a , b} "], ids=["one run of blanks", "unclosed braces", "closed braces"])
def test_dropping_the_blanks_grows_linearly(unit):
    ratio, _ = growth(lambda k: partial(braces.without_blanks, "{a,b" + unit * k + "x}"), 1000)
    assert ratio < GROWTH_LIMIT
