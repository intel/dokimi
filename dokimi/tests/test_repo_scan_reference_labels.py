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
from dokimi.repos.l0.references import read_references

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\n"
ISSUE = """# AGENTS.md

- Read the [guide][guide] first.
- A misspelt label: the [guide][giude].
- A collapsed reference with no definition: [setup][].
- An inline link that was meant as a reference: [guide](guide).

[guide]: docs/guide.md
"""
HINT = "; [guide] is a reference definition of this file: [guide][guide]?"


def _scan(capsys, tmp_path: Path, agents: str, kinds: tuple[str, ...] = ("link",), workflow: str = "") -> tuple[list[tuple], int]:
    data, code = _run(capsys, tmp_path, agents, workflow=workflow)
    return [(c["file"], c["line"], c["kind"], c["claim"], c["status"], c["why"]) for c in data["claims"] if c["kind"] in kinds], code


def _run(capsys, tmp_path: Path, agents: str, extra: tuple[str, ...] = (), workflow: str = "") -> tuple[dict, int]:
    root = tmp_path / "repo"
    (root / ".github/dokimi").mkdir(parents=True)
    if workflow:
        (root / ".github/workflows").mkdir()
        (root / ".github/workflows/ci.yml").write_text(workflow, encoding="utf-8")
    (root / ".github/dokimi/repo.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/guide.md").write_text("# Guide\n", encoding="utf-8")
    (root / "AGENTS.md").write_text(agents, encoding="utf-8")
    argv = ["repo", "scan", str(root), "--json", "--manifest", ".github/dokimi/repo.yaml", "--fail-on", "fail", *extra]
    args = build_parser().parse_args(argv)
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return json.loads(capsys.readouterr().out)["data"], code


def test_the_report_of_the_issue(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, ISSUE)
    assert claims == [
        ("AGENTS.md", 3, "link", "[guide][guide]", "ok", "[guide] is defined in AGENTS.md"),
        ("AGENTS.md", 4, "link", "[guide][giude]", "unresolved", "no reference definition [giude] in AGENTS.md"),
        ("AGENTS.md", 5, "link", "[setup][]", "unresolved", "no reference definition [setup] in AGENTS.md"),
        ("AGENTS.md", 6, "link", "guide", "fail", "guide does not exist" + HINT),
        ("AGENTS.md", 8, "link", "docs/guide.md", "ok", "resolves to docs/guide.md"),
    ]
    assert code == 1


@pytest.mark.parametrize("text", ["[UI][console] fixed.\n", "weights[i][j] is the cell.\n", "[GitHub#36][Patch by x] fixed.\n"])
def test_a_reference_text_with_no_definition_is_unresolved_and_passes_fail_on_fail(capsys, tmp_path, text):
    claims, code = _scan(capsys, tmp_path, text)
    assert [(c[4], c[5].startswith("no reference definition")) for c in claims] == [("unresolved", True)] and code == 0


def test_under_a_baseline_a_reference_that_lost_its_definition_fails_and_a_never_defined_one_does_not(capsys, tmp_path):
    base, _ = _run(capsys, tmp_path / "base", "See [a][g] and [b][never].\n\n[g]: docs/guide.md\n")
    report = tmp_path / "base.json"
    report.write_text(json.dumps(base), encoding="utf-8")
    head, code = _run(capsys, tmp_path / "head", "See [a][g] and [b][never].\n", extra=("--baseline", str(report)))
    assert [(c["claim"], c["status"]) for c in head["claims"] if c["kind"] == "link"] == [("[a][g]", "fail_regressed"), ("[b][never]", "unresolved")] and code == 1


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
    "Set it [optional][^note] here.\n\n[^note]: Only on Linux hosts.\n",
    "A footnote as the text [^1][nope] of a reference.\n\n[^1]: text\n",
    "An image ![alt][nope] and ![nope][].\n",
    "A definition has no use:\n\n[nope]: docs/guide.md\n[Other]: docs/guide.md \"see [t][nope]\"\n",
    "An escaped \\[t][nope] bracket.\n",
    "A link [t](docs/guide.md)[nope] and an empty [][].\n",
    "A blank label [t][ ] and a bracketed one [t][a [b] c].\n\n[guide]: docs/guide.md\n",
    "An unclosed label [t][nope\n",
    "[a] and an unclosed text [nope\n",
    "A * star and an unclosed [text and [t][nope\n",
    "A *star* and a [shortcut] before [t][a [b] c][] too.\n",
    "A line first.\n![an image [t][nope] alt](docs/guide.md)\n",
    "A link inside the text [a [known]][nope].\n\n[known]: docs/guide.md\n",
])
def test_no_claim_where_no_reference_is_read(capsys, tmp_path, text):
    claims, _ = _scan(capsys, tmp_path, text)
    assert [c for c in claims if c[5].startswith("no reference definition") or " is defined in " in c[5]] == []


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


@pytest.mark.parametrize("definitions", ["[The-Guide]: docs/guide.md\n", "[ The-Guide ]: docs/guide.md\n", "[The-Guide]: docs/guide.md\n[THE-GUIDE]: docs/guide.md\n"])
def test_the_hint_names_the_label_as_the_definition_spells_it(capsys, tmp_path, definitions):
    claims, _ = _scan(capsys, tmp_path, f"Read [x](the-guide).\n\n{definitions}")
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
    assert [(c[1], c[4]) for c in claims if c[1] == 1] == [(1, "unresolved")] and code == 0


def test_a_multi_line_label_stops_at_a_bracket_and_at_the_label_limit(capsys, tmp_path):
    long = "a" * 600
    text = f"Read [t][long text label] and [t][{long} {long}].\n\n[long\ntext [x]\nlabel]: docs/guide.md\n\n[{long}\n{long}]: docs/guide.md\n"
    claims, _ = _scan(capsys, tmp_path, text)
    assert [(c[4]) for c in claims if c[1] == 1] == ["unresolved", "unresolved"]


def test_a_label_of_999_characters_is_defined_and_one_of_1000_is_not(capsys, tmp_path):
    def status(first: int) -> str:
        label = f"{'a' * first} {'b' * 499}"
        claims, _ = _scan(capsys, tmp_path / str(first), f"Read [t][{label}].\n\n[{'a' * first}\n{'b' * 499}]: docs/guide.md\n")
        return next(c[4] for c in claims if c[1] == 1)
    assert (status(499), status(500)) == ("ok", "unresolved")


def test_adjacent_references_are_each_read(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "See [a][known][b][missing] and ![i][known][c][gone].\n\n[known]: docs/guide.md\n")
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[a][known]", "ok"), ("[b][missing]", "unresolved"), ("[c][gone]", "unresolved")] and code == 0


def test_adjacent_undefined_references_make_no_claim_across_their_labels(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[a][missing][b][gone]\n")
    assert [(c[3], c[4]) for c in claims] == [("[a][missing]", "unresolved"), ("[b][gone]", "unresolved")] and code == 0


def test_a_reference_in_the_text_of_a_reference_keeps_the_outer_label_out_of_a_pair(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[see [a][x]][y][b][z]\n")
    assert [(c[3], c[4]) for c in claims] == [("[see [a][x]][y]", "unresolved"), ("[a][x]", "unresolved"), ("[b][z]", "unresolved")] and code == 0


@pytest.mark.parametrize("rest", ["(unclosed", "(two words)"])
def test_an_undefined_reference_followed_by_parentheses_that_are_no_link_is_a_failed_use(capsys, tmp_path, rest):
    claims, code = _scan(capsys, tmp_path, f"[guide][missing]{rest}\n")
    assert [(c[3], c[4], c[5]) for c in claims] == [("[guide][missing]", "unresolved", "no reference definition [missing] in AGENTS.md")] and code == 0


def test_an_undefined_label_before_parentheses_that_are_a_link_is_the_text_of_that_link(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[guide][missing](docs/guide.md)\n")
    assert [(c[3], c[4]) for c in claims] == [("docs/guide.md", "ok")] and code == 0


@pytest.mark.parametrize("use", ["[guide][ok](appendix)", "[ok][](appendix)", "[ok][ok](appendix)"])
def test_a_defined_reference_followed_by_parentheses_is_a_use_and_the_parentheses_are_text(capsys, tmp_path, use):
    claims, code = _scan(capsys, tmp_path, f"{use}\n\n[ok]: docs/guide.md\n")
    assert [(c[4], c[5]) for c in claims if c[1] == 1] == [("ok", "[ok] is defined in AGENTS.md")] and code == 0


def test_each_of_two_equal_parentheses_after_defined_references_is_text(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[a][ok](appendix) and [b][ok](appendix).\n\n[ok]: docs/guide.md\n")
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[a][ok]", "ok"), ("[b][ok]", "ok")] and code == 0


def test_only_the_parentheses_after_a_defined_reference_are_text(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[a][ok](docs/guide.md) and [b](docs/guide.md).\nSee [c][o\nk](nowhere) and [d][gone](nowhere).\n\n[ok]: docs/guide.md\n[o k]: docs/guide.md\n")
    assert sorted((c[1], c[3], c[4]) for c in claims if c[1] < 4) == sorted([
        (1, "docs/guide.md", "ok"), (3, "nowhere", "fail"), (1, "[a][ok]", "ok"), (2, "[c][o k]", "ok"),
    ]) and code == 1


def test_the_parentheses_after_a_defined_reference_name_no_workflow_for_a_version_claim(capsys, tmp_path):
    workflow = "on: push\njobs:\n  t:\n    strategy:\n      matrix:\n        python-version: ['3.14']\n"
    text = "Python 3.10-3.11 [guide][ok](.github/workflows/ci.yml)\n\n[ok]: docs/guide.md\n"
    claims, code = _scan(capsys, tmp_path, text, kinds=("link", "python_versions"), workflow=workflow)
    assert [(c[1], c[2], c[4]) for c in claims if c[1] == 1] == [(1, "link", "ok")] and code == 0
    claims, code = _scan(capsys, tmp_path / "inline", "Python 3.10-3.11 [guide](.github/workflows/ci.yml)\n", kinds=("python_versions",), workflow=workflow)
    assert [(c[1], c[4]) for c in claims] == [(1, "fail")] and code == 1


@pytest.mark.parametrize("target", ["docs/`guide`.md", "docs/`x y`.md", "`a`/`b`.md"])
def test_a_code_span_in_the_parentheses_after_a_defined_reference_leaves_them_text(capsys, tmp_path, target):
    claims, code = _scan(capsys, tmp_path, f"Read [a][ok]({target}).\n\n[ok]: docs/guide.md\n")
    assert [(c[1], c[3], c[4]) for c in claims] == [(1, "[a][ok]", "ok"), (3, "docs/guide.md", "ok")] and code == 0


@pytest.mark.parametrize("rest", ["(unclosed", "()", "(two words)"])
def test_a_defined_reference_followed_by_parentheses_that_are_no_link_is_a_use(capsys, tmp_path, rest):
    claims, code = _scan(capsys, tmp_path, f"Read [a][ok]{rest}.\n\n[ok]: docs/guide.md\n")
    assert [(c[1], c[3], c[4]) for c in claims] == [(1, "[a][ok]", "ok"), (3, "docs/guide.md", "ok")] and code == 0


def test_a_link_inside_the_parentheses_after_a_defined_reference_is_still_checked(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[guide][ok]([details](missing.md)) and [b][ok]([more](docs/guide.md)).\n\n[ok]: docs/guide.md\n")
    assert sorted((c[3], c[4]) for c in claims if c[1] == 1) == sorted([
        ("missing.md", "fail"), ("docs/guide.md", "ok"), ("[guide][ok]", "ok"), ("[b][ok]", "ok"),
    ]) and code == 1


def test_parentheses_over_two_lines_after_a_defined_reference_do_not_hide_a_link_of_the_first_line(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[real](missing.md) [a][ok](\nmissing.md)\n\n[ok]: docs/guide.md\n")
    assert [(c[1], c[3], c[4]) for c in claims if c[1] == 1] == [(1, "missing.md", "fail"), (1, "[a][ok]", "ok")] and code == 1


def test_a_reference_followed_by_parentheses_inside_the_parentheses_after_a_defined_reference_is_text_too(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[a][ok]([b][ok](missing.md)) and [c][ok]([d](missing.md))\n\n[ok]: docs/guide.md\n")
    assert sorted((c[3], c[4]) for c in claims if c[1] == 1) == sorted([
        ("[a][ok]", "ok"), ("[b][ok]", "ok"), ("[c][ok]", "ok"), ("missing.md", "fail"),
    ]) and code == 1


@pytest.mark.parametrize("opener, claimed", [("\\!", True), ("\\\\\\!", True), ("!", False), ("\\\\!", False)])
def test_only_an_unescaped_exclamation_mark_makes_an_image(capsys, tmp_path, opener, claimed):
    claims, code = _scan(capsys, tmp_path, f"Read {opener}[guide][missing].\n")
    assert [(c[3], c[4]) for c in claims] == ([("[guide][missing]", "unresolved")] if claimed else []) and code == 0


def test_an_image_at_the_start_of_a_text_ending_in_a_backslash_is_no_reference(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "![guide][missing]\\\n")
    assert claims == [] and code == 0


def test_brackets_in_an_inline_link_target_are_no_reference(capsys, tmp_path):
    claims, code = _scan(capsys, tmp_path, "[example](https://example.invalid/[foo][bar]) and [x][nope](docs/guide.md) and [y][zz].\n")
    assert [(c[3], c[4]) for c in claims] == [("docs/guide.md", "ok"), ("[y][zz]", "unresolved")] and code == 0


def test_a_code_span_between_brackets_does_not_join_them(capsys, tmp_path):
    claims, _ = _scan(capsys, tmp_path, "A [left]`code`[right] and [a]`b`[c][] and [t][`x`].\n\n[`x`]: docs/guide.md\n")
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[c][]", "unresolved"), ("[t][`x`]", "ok")]


def test_references_keep_labels_and_uses_out_of_the_links():
    text = "A [t][Lab] and [Lab][].\n\n[Lab]: docs/guide.md\n"
    assert split(text).links == [(3, "docs/guide.md", "[Lab]: docs/guide.md")]
    found = read_references(text)
    assert found.labels == {"LAB": "Lab"}
    assert found.uses == [(1, "Lab", "[t][Lab]", "A [t][Lab] and [Lab][]."), (1, "Lab", "[Lab][]", "A [t][Lab] and [Lab][].")]


def test_a_use_whose_text_holds_brackets_or_whose_label_goes_over_lines_is_read(capsys, tmp_path):
    text = "See [see [details]][missing] and [a *b*][known].\nRead [text][long\nlabel] too.\n\n[known]: docs/guide.md\n"
    claims, code = _scan(capsys, tmp_path, text)
    assert [(c[1], c[3], c[4], c[5]) for c in claims if c[1] <= 3] == [
        (1, "[see [details]][missing]", "unresolved", "no reference definition [missing] in AGENTS.md"),
        (1, "[a *b*][known]", "ok", "[known] is defined in AGENTS.md"),
        (2, "[text][long label]", "unresolved", "no reference definition [long label] in AGENTS.md"),
    ] and code == 0


@pytest.mark.parametrize("text", [
    "Read [text][guide].\n\n[guide]:\n# Heading\n",
    "Read [text][guide].\n\n[guide]:\n- an item\n",
    "Read [text][guide].\n\n[guide]: docs/guide.md extra words\n",
])
def test_a_definition_whose_destination_is_not_valid_defines_nothing(capsys, tmp_path, text):
    claims, code = _scan(capsys, tmp_path, text)
    assert [(c[3], c[4]) for c in claims if c[1] == 1] == [("[text][guide]", "unresolved")] and code == 0


@pytest.mark.parametrize("text", [
    "Read ``[text][missing]`` and ```[a][b]```.\n",
    "Read ``a ` [text][missing] ` b``.\n",
    "    [text][missing]\n",
    "A paragraph\n\n\t[text][missing]\n",
    "- item\n\n      [text][missing]\n",
    "See <https://example.invalid/[foo][bar]> and <mailto:a@example.invalid>.\n",
    "Raw <a href=\"x\" title=\"[foo][bar]\">link</a> and <!-- [foo][bar] -->.\n",
    "<div>\n[foo][bar]\n</div>\n",
])
def test_code_autolinks_and_raw_html_hold_no_use(capsys, tmp_path, text):
    claims, _ = _scan(capsys, tmp_path, text)
    assert [c for c in claims if c[5].startswith("no reference definition") or " is defined in " in c[5]] == []


@pytest.mark.parametrize("definition", [
    "[long\nlabel]: https://example.invalid/[a][missing]\n",
    "[long\nlabel]:\nhttps://example.invalid/[a][missing]\n",
    "[long\nlabel]: <https://example.invalid/[a][missing]> \"a title\nwith [b][gone]\"\n",
])
def test_the_continuation_of_a_definition_holds_no_use(capsys, tmp_path, definition):
    claims, code = _scan(capsys, tmp_path, f"Read [t][long label].\n\n{definition}")
    assert [(c[3], c[4]) for c in claims if c[3].startswith("[")] == [("[t][long label]", "ok")] and code == 0
