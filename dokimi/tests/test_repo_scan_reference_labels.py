# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1672: a full or collapsed reference link is a `link` claim against the labels its file defines, and an inline link
whose target is such a label says so (docs/repo-evaluation-contract.md, the generic adapter)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.markdown import split

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\n"
ISSUE = """# AGENTS.md

- Read the [guide][guide] first.
- A misspelt label: the [guide][giude].
- A collapsed reference with no definition: [setup][].
- An inline link that was meant as a reference: [guide](guide).

[guide]: docs/guide.md
"""
HINT = "; [guide] is a reference definition of this file: [guide][guide]?"


def _scan(capsys, tmp_path: Path, agents: str) -> tuple[list[tuple], int]:
    root = tmp_path / "repo"
    (root / ".github/dokimi").mkdir(parents=True)
    (root / ".github/dokimi/repo.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/guide.md").write_text("# Guide\n", encoding="utf-8")
    (root / "AGENTS.md").write_text(agents, encoding="utf-8")
    argv = ["repo", "scan", str(root), "--json", "--manifest", ".github/dokimi/repo.yaml", "--fail-on", "fail"]
    args = build_parser().parse_args(argv)
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    claims = json.loads(capsys.readouterr().out)["data"]["claims"]
    return [(c["file"], c["line"], c["kind"], c["claim"], c["status"], c["why"]) for c in claims if c["kind"] == "link"], code


def test_the_report_of_the_issue(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, ISSUE)
    assert claims == [
        ("AGENTS.md", 3, "link", "[guide][guide]", "ok", "[guide] is defined in AGENTS.md"),
        ("AGENTS.md", 4, "link", "[guide][giude]", "fail", "no reference definition [giude] in AGENTS.md"),
        ("AGENTS.md", 5, "link", "[setup][]", "fail", "no reference definition [setup] in AGENTS.md"),
        ("AGENTS.md", 6, "link", "guide", "fail", "guide does not exist" + HINT),
        ("AGENTS.md", 8, "link", "docs/guide.md", "ok", "resolves to docs/guide.md"),
    ]
    assert code == 1


def test_a_file_with_every_label_defined_passes(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "See [a][g] and [g][].\n\n[g]: docs/guide.md\n")
    assert [c[4] for c in claims] == ["ok", "ok", "ok"] and code == 0


@pytest.mark.parametrize("use, label", [("[t][GUIDE]", "GUIDE"), ("[Guide][]", "Guide"), ("[t][a   b]", "a   b"), ("[t][ a\tb ]", " a\tb ")])
def test_labels_match_case_folded_with_inner_white_space_collapsed(capsys, tmp_path, use, label):
    claims, _ = _scan(capsys, tmp_path, f"Read {use}.\n\n[guide]: docs/guide.md\n[a b]: docs/guide.md\n")
    assert [(c[3], c[4], c[5]) for c in claims if c[1] == 1] == [(use, "ok", f"[{label}] is defined in AGENTS.md")]


@pytest.mark.parametrize("text", [
    "Read `[t][nope]` and `[nope][]`.\n",
    "```\n[t][nope]\n[nope][]\n```\n",
    "A shortcut [giude] and [WIP] and [1].\n",
    "A footnote[^1] and [^note][].\n\n[^1]: text\n",
    "An image ![alt][nope] and ![nope][].\n",
    "A definition has no use:\n\n[nope]: docs/guide.md\n[Other]: docs/guide.md \"see [t][nope]\"\n",
    "An escaped \\[t][nope] bracket.\n",
    "A link [t](docs/guide.md)[nope] and an empty [][].\n",
])
def test_no_claim_where_no_reference_is_read(capsys, tmp_path, text):
    claims, _ = _scan(capsys, tmp_path, text)
    assert [c for c in claims if c[3].startswith("[")] == []


def test_a_label_defined_twice_is_defined_and_each_target_is_its_own_claim(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "Use [t][Dup].\n\n[dup]: docs/guide.md\n[DUP]: docs/gone.md\n")
    assert [(c[1], c[4]) for c in claims] == [(1, "ok"), (3, "ok"), (4, "fail")]


def test_a_definition_in_a_quote_or_a_list_item_defines_its_label(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "Use [t][q] and [t][l] and [t][next].\n\n> [q]: docs/guide.md\n- [l]: docs/guide.md\n\n[next]:\n  docs/guide.md\n")
    assert [c[4] for c in claims if c[1] == 1] == ["ok", "ok", "ok"]


def test_an_inline_link_that_is_no_label_gets_no_hint(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "Read [x](gone).\n\n[guide]: docs/guide.md\n")
    assert claims[0] == ("AGENTS.md", 1, "link", "gone", "fail", "gone does not exist")


def test_a_link_that_resolves_gets_no_hint_though_its_target_is_a_label(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "Read [x](docs/guide.md) and [y](<  >).\n\n[docs/guide.md]: docs/guide.md\n[ ]: docs/guide.md\n")
    assert [(c[3], c[4], c[5]) for c in claims if c[1] == 1] == [("docs/guide.md", "ok", "resolves to docs/guide.md"), ("<  >", "fail", "   does not exist")]


def test_the_hint_names_the_label_as_the_definition_spells_it(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "Read [x](the-guide).\n\n[The-Guide]: docs/guide.md\n")
    assert claims[0][5] == "the-guide does not exist; [The-Guide] is a reference definition of this file: [The-Guide][The-Guide]?"


@pytest.mark.parametrize("definition", [
    "[guide]:docs/guide.md\n",
    "[guide]:\ndocs/guide.md\n",
    "[long\nlabel]: docs/guide.md\n",
    "> [long\n> label]:\n> docs/guide.md\n",
])
def test_a_definition_in_any_layout_defines_its_label(capsys, tmp_path, definition):
    label = "long label" if "long" in definition else "guide"
    claims, code = _scan(capsys, tmp_path, f"Read [text][{label}].\n\n{definition}")
    assert [(c[1], c[4], c[5]) for c in claims if c[1] == 1] == [(1, "ok", f"[{label}] is defined in AGENTS.md")] and code == 0


@pytest.mark.parametrize("definition", ["[guide]:\n", "[guide]:  \n\ntext\n", "[long\nlabel]:\n", "[long\nlabel\n", "[long\n\nlabel]: docs/guide.md\n", "[long\ntext [a] label]: docs/guide.md\n"])
def test_a_definition_with_no_target_or_a_broken_label_defines_nothing(capsys, tmp_path, definition):
    label = "long label" if "long" in definition else "guide"
    claims, code = _scan(capsys, tmp_path, f"Read [text][{label}].\n\n{definition}")
    assert [(c[1], c[4]) for c in claims if c[1] == 1] == [(1, "fail")] and code == 1


def test_a_multi_line_label_stops_at_a_bracket_and_at_the_label_limit(capsys, tmp_path):
    long = "a" * 600
    text = f"Read [t][long text label] and [t][{long} {long}].\n\n[long\ntext [x]\nlabel]: docs/guide.md\n\n[{long}\n{long}]: docs/guide.md\n"
    claims, _ = _scan(capsys, tmp_path, text)
    assert [(c[4]) for c in claims if c[1] == 1] == ["fail", "fail"]


def test_a_label_of_999_characters_is_defined_and_one_of_1000_is_not(capsys, tmp_path):
    def status(first: int) -> str:
        label = f"{'a' * first} {'b' * 499}"
        claims, _ = _scan(capsys, tmp_path / str(first), f"Read [t][{label}].\n\n[{'a' * first}\n{'b' * 499}]: docs/guide.md\n")
        return next(c[4] for c in claims if c[1] == 1)
    assert (status(499), status(500)) == ("ok", "fail")


def test_adjacent_references_are_each_read(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "See [a][known][b][missing] and ![i][known][c][gone].\n\n[known]: docs/guide.md\n")
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[a][known]", "ok"), ("[b][missing]", "fail"), ("[c][gone]", "fail")] and code == 1


def test_brackets_in_an_inline_link_target_are_no_reference(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[example](https://example.invalid/[foo][bar]) and [x][nope](docs/guide.md) and [y][zz].\n")
    assert [(c[3], c[4]) for c in claims] == [("docs/guide.md", "ok"), ("[y][zz]", "fail")] and code == 1


def test_a_code_span_between_brackets_does_not_join_them(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "A [left]`code`[right] and [a]`b`[c][] and [t][`x`].\n\n[`x`]: docs/guide.md\n")
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[c][]", "fail"), ("[t][`x`]", "ok")]


def test_split_keeps_labels_and_references_out_of_the_links():
    pieces = split("A [t][Lab] and [Lab][].\n\n[Lab]: docs/guide.md\n")
    assert pieces.links == [(3, "docs/guide.md", "[Lab]: docs/guide.md")]
    assert pieces.labels == {"lab": "Lab"}
    assert [(n, label, written) for n, label, written, _ in pieces.refs] == [(1, "Lab", "[t][Lab]"), (1, "Lab", "[Lab][]")]
