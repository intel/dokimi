# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2089: ``repo scan`` checks a TOML table the guidance names, such as ``[tool.toy-ci]``.

Contract: repo-evaluation-contract.md §8, the paragraph that starts "A code span that is a TOML table header".
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.scan_toml_helpers import scan, write_tree

PYPROJECT = '[project]\nname = "toy"\nversion = "0.1"\n\n[tool.toy-ci]\nplatforms = ["linux"]\n'
LINE = "The CI platforms are in `[tool.toy-ci]` of `pyproject.toml`."
DEEP = "x = " + "[" * sys.getrecursionlimit() + "]" * sys.getrecursionlimit() + "\n"
LONG = "x = " + "1" * 5000 + "\n"
DOUBT = "; a TOML file the line names was only guessed or not found"

Row = tuple[str, str, str]


def tables(capsys, root: Path, files: dict[str, str], toml: str | None = None) -> list[Row]:
    """``(claim, status, why)`` of the table claims of a scan of ``files``."""
    return rows(scan(capsys, write_tree(root, files), toml)[1]["data"])


def rows(data: dict[str, Any]) -> list[Row]:
    return [(c["claim"], c["status"], c["why"]) for c in data["claims"] if c["kind"] == "toml_table"]


def on_line(capsys, root: Path, line: str, pyproject: str = PYPROJECT, **files: str) -> list[Row]:
    named = {k.replace("__", "/").replace("_toml", ".toml"): v for k, v in files.items()}
    return tables(capsys, root, {"AGENTS.md": f"# A\n\n- {line}\n", "pyproject.toml": pyproject} | named)


def test_a_renamed_table_fails_the_gate_with_and_without_a_baseline(tmp_path, capsys):
    # #2089's reproduction: "`ok` at `pyproject.toml:5`. After the rename, it is `fail`, and the scan exits 1"
    root = write_tree(tmp_path / "r", {"AGENTS.md": f"# AGENTS.md\n\n- {LINE}\n", "pyproject.toml": PYPROJECT})
    base = str(tmp_path / "base.json")
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--out", base)
    assert (code, rows(doc["data"])) == (0, [("[tool.toy-ci]", "ok", "pyproject.toml:5")])
    write_tree(root, {"pyproject.toml": PYPROJECT.replace("toy-ci", "ci")})
    missing = [("[tool.toy-ci]", "fail", "pyproject.toml has no table [tool.toy-ci]")]
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", base)
    assert (code, rows(doc["data"]), doc["data"]["baseline"]["new"]) == (1, missing, 1)
    code, doc = scan(capsys, root, None, "--fail-on", "fail")
    assert (code, rows(doc["data"])) == (1, missing)


def test_a_line_updated_with_a_renamed_toml_file_stays_ok_under_a_baseline(tmp_path, capsys):
    # contract: "The claim has no `match`"
    files = {"AGENTS.md": "- `[lint]` of `ruff.toml`\n", "ruff.toml": "[lint]\n"}
    root, base = write_tree(tmp_path / "r", files), str(tmp_path / "base.json")
    scan(capsys, root, None, "--out", base)
    (root / "ruff.toml").rename(root / "lint.toml")
    write_tree(root, {"AGENTS.md": "- `[lint]` of `lint.toml`\n"})
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", base)
    assert (code, rows(doc["data"])) == (0, [("[lint]", "ok", "lint.toml:1")])


@pytest.mark.parametrize("span, toml, why", [
    ("[tool.x]", "[tool.x]\n", "pyproject.toml:1"),
    ("[tool.x]", "\n  [ tool . 'x' ]  # why\n", "pyproject.toml:2"),
    ('[ tool."x" ]', "[tool.x]\n", "pyproject.toml:1"),
    ('[tool."a.b"]', '[tool."a.b"]\n', "pyproject.toml:1"),
    ("[tool.x]", "[[tool.x]]\n[[tool.x]]\n", "pyproject.toml:1"),
    ("[[tool.x]]", "[tool.x]\n", "pyproject.toml:1"),
    ("[tool.x.y]", "[[tool.x]]\n[tool.x.y]\n", "pyproject.toml:2"),
    ("[tool.x]", "[tool]\nx.a = 1\n", "pyproject.toml"),
    ("[tool.x]", "[tool]\nx = {a = 1}\n", "pyproject.toml"),
    ("[tool.x]", "[tool]\nx = [{a = 1}]\n", "pyproject.toml"),
    ("[tool]", "[tool.x]\n", "pyproject.toml"),
    ("[tool.x]", "[tool]\na = '''\n[tool.x]\n'''\nb = \"\"\"\n[tool.x]\\\"\"\"\n[tool.x]\"\"\"\"\n[tool.x]\n", "pyproject.toml:8"),
    ("[tool.x]", "[tool]\na = [ # ] it's\n  ['tool.x'],\n  [\n[1]\n]]\n[tool.x]\n", "pyproject.toml:7"),
    ("[tool.x]", "[tool]\r\n[tool.x]\r\n", "pyproject.toml:2"),
])
def test_a_table_is_ok_by_whatever_syntax_the_file_defines_it(tmp_path, capsys, span, toml, why):
    # contract: "as a header, a dotted key or an inline table, or as the parent of one", "names the line of the header"
    assert on_line(capsys, tmp_path, f"`pyproject.toml` has `{span}`", toml) == [(span, "ok", why)]


def test_a_header_like_array_element_is_not_the_header(tmp_path, capsys):
    # contract: "a line inside a multi-line string or array is no header"
    got = on_line(capsys, tmp_path, "`[lint]` of `ruff.toml`", ruff_toml="a = [\n  ['lint']\n]\n[lint]\n")
    assert got == [("[lint]", "ok", "ruff.toml:4")]


@pytest.mark.parametrize("toml", ["[tool]\nx = 1\n", "[tool]\nx = ['a']\n", "[tool]\nx = [1, {a = 1}]\n", "tool = 1\n", "[tool.y]\n", ""])
def test_a_plain_value_or_another_table_is_no_table(tmp_path, capsys, toml):
    # contract: "A key that holds a plain value is no table"
    assert on_line(capsys, tmp_path, "`[tool.x]` of `pyproject.toml`", toml) == [
        ("[tool.x]", "fail", "pyproject.toml has no table [tool.x]")]


def test_a_line_that_names_several_files_needs_the_table_in_one(tmp_path, capsys):
    # contract: "`ok` when one of them defines the table", and `fail` names them all
    files = {"a_toml": "[y]\n", "b_toml": "[x]\n"}
    assert on_line(capsys, tmp_path, "`[x]` of `a.toml` or `b.toml`", **files) == [("[x]", "ok", "b.toml:1")]
    assert on_line(capsys, tmp_path, "`[z]` of `a.toml` or `b.toml`", **files) == [
        ("[z]", "fail", "a.toml, b.toml have no table [z]")]


def test_a_file_the_line_only_guesses_leaves_a_missing_table_unresolved(tmp_path, capsys):
    # contract: "When a TOML file of the line was only guessed ... or not found, a missing table is `unresolved`"
    files = {"sub__conf_toml": "[y]\n", "sub__deep__c_toml": "[y]\n"}
    for name, path in (("conf.toml", "sub/conf.toml"), ("deep/c.toml", "sub/deep/c.toml")):
        assert on_line(capsys, tmp_path, f"`[x]` of `{name}`", **files) == [("[x]", "unresolved", f"{path} has no table [x]{DOUBT}")]
        assert on_line(capsys, tmp_path, f"`[y]` of `{name}`", **files) == [("[y]", "ok", f"{path}:1")]
    assert on_line(capsys, tmp_path, "`[tool.x]` of `pyproject.toml`, or `ruff.toml`") == [
        ("[tool.x]", "unresolved", f"pyproject.toml has no table [tool.x]{DOUBT}")]


def test_a_line_whose_toml_file_is_not_found_claims_no_other_file(tmp_path, capsys):
    # contract: "a line whose only TOML files are not found gives no claim"
    assert on_line(capsys, tmp_path, "`[tool.toy-ci]` of `gone/pyproject.toml`") == []


def test_with_no_file_on_the_line_the_nearest_pyproject_is_read(tmp_path, capsys):
    # contract: "read in the nearest `pyproject.toml` from the guidance file's directory up"
    files = {"pyproject.toml": "[tool.root]\n", "sub/pyproject.toml": "[tool.sub]\n",
             "sub/deep/AGENTS.md": "- `[tool.sub]`\n- `[tool.root]`\n"}
    assert tables(capsys, tmp_path, files) == [
        ("[tool.sub]", "ok", "sub/pyproject.toml:1"),
        ("[tool.root]", "unresolved", "sub/pyproject.toml has no table [tool.root]; the line names no TOML file, so it may mean another")]


def test_a_copilot_instruction_file_reads_the_root_pyproject(tmp_path, capsys):
    # contract: "the root only for a Copilot instruction file"
    files = {"pyproject.toml": "[tool.root]\n", ".github/pyproject.toml": "[tool.sub]\n", ".github/copilot-instructions.md": "Set `[tool.root]`.\n"}
    assert tables(capsys, tmp_path, files) == [("[tool.root]", "ok", "pyproject.toml:1")]


def test_a_table_removed_from_the_file_no_line_names_regresses_under_a_baseline(tmp_path, capsys):
    # contract: "a missing one is `unresolved`, which `--baseline` makes `fail_regressed` when it resolved there"
    root = write_tree(tmp_path / "r", {"AGENTS.md": "- Set `[tool.toy-ci]`.\n", "pyproject.toml": PYPROJECT})
    base = str(tmp_path / "base.json")
    scan(capsys, root, None, "--out", base)
    write_tree(root, {"pyproject.toml": "[project]\n"})
    code, doc = scan(capsys, root, None, "--fail-on", "fail")
    assert (code, [r[1] for r in rows(doc["data"])]) == (0, ["unresolved"])
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", base)
    assert (code, [r[1] for r in rows(doc["data"])]) == (1, ["fail_regressed"])


@pytest.mark.parametrize("line, pyproject", [
    ('`platforms = x` or `["linux"]` in `pyproject.toml`', PYPROJECT),
    ("`[1]`, `[[1]]`, `[true]`, `[1.5]` in `ruff.toml`", PYPROJECT),
    (f"`[{'1' * 5000}]` in `ruff.toml`", PYPROJECT),
    ("the `[test]` extra in `pyproject.toml`", PYPROJECT),
    ("the `[test]` extra in `pyproject.toml`", "not toml"),
    ("`CHANGELOG.md` updated with a `[gh-NNN]` link", PYPROJECT),
    ("`[metadata]` of `setup.cfg` and a note `[^1]` and `[dependency-groups]`", PYPROJECT),
    ("`[a b]`, `[a.]`, `[a]b`, `[lint] # x`, `[[tool.x]`, `[]`, `x[0]` in `ruff.toml`", PYPROJECT),
])
def test_a_bracketed_span_that_names_no_table_gives_no_claim(tmp_path, capsys, line, pyproject):
    # contract: the sentence that starts "No claim:"
    assert on_line(capsys, tmp_path, line, pyproject, ruff_toml="[lint]\n") == []


def test_no_pyproject_above_the_file_gives_no_claim(tmp_path, capsys):
    # contract: "with none, no claim"
    assert tables(capsys, tmp_path, {"AGENTS.md": "- Set `[tool.x]`.\n", "sub/pyproject.toml": "[tool.x]\n"}) == []


@pytest.mark.parametrize("key, status", [
    ("project", "fail"), ("build-system", "fail"), ("tool.x", "fail"), ("dependency-groups", "fail"), ("own", "ok"), ("own.sub", "fail")])
def test_a_pyproject_table_starts_with_a_key_the_file_may_have(tmp_path, capsys, key, status):
    # contract: "a first key that ... is none of the four ... and that the file does not have at its top level"
    assert [r[1] for r in on_line(capsys, tmp_path, f"`[{key}]` of `pyproject.toml`", "[own]\n")] == [status]


@pytest.mark.parametrize("text, reason", [
    ("[tool\n", "pyproject.toml is not valid TOML"), (LONG, "pyproject.toml cannot be parsed"), (DEEP, "pyproject.toml "),
    ("a\0", "pyproject.toml was not read (binary (a NUL byte))")])
def test_a_file_that_cannot_be_parsed_leaves_the_claim_unresolved(tmp_path, capsys, text, reason):
    # contract: "A file that is not TOML, is nested too deep or holds an integer of over 4300 digits, or that was not read"
    got = on_line(capsys, tmp_path, LINE, text)
    assert [(status, why.startswith(reason), "has no table" in why) for _, status, why in got] == [("unresolved", True, False)]


def test_a_table_in_one_file_is_ok_when_the_other_cannot_be_parsed(tmp_path, capsys):
    # contract: "`ok` when one of them defines the table"
    files = {"a_toml": "[", "b_toml": "[x]\n"}
    assert on_line(capsys, tmp_path, "`[x]` of `a.toml` or `b.toml`", **files) == [("[x]", "ok", "b.toml:1")]
    assert on_line(capsys, tmp_path, "`[z]` of `a.toml` or `b.toml`", **files) == [("[z]", "unresolved", "a.toml is not valid TOML")]


def test_a_file_below_a_link_to_a_directory_is_read(tmp_path, capsys):
    # contract: "A link to a directory inside the tree is followed, as in a checkout"
    root = write_tree(tmp_path / "r", {"real/c.toml": "[x]\n", "AGENTS.md": "- `[x]` and `[y]` of `link/c.toml`\n"})
    (root / "link").symlink_to("real", target_is_directory=True)
    assert tables(capsys, root, {}) == [("[x]", "ok", "link/c.toml:1"), ("[y]", "fail", "link/c.toml has no table [y]")]


def test_an_ignore_entry_settles_a_missing_table(tmp_path, capsys):
    # contract: "An `[[ignore]]` pattern is an fnmatch, where `[` opens a set"
    toml = '[[ignore]]\nkind = "toml_table"\npattern = "[[]tool.toy-ci]"\nreason = "kept in another branch"\n'
    files = {"AGENTS.md": f"- {LINE}\n", "pyproject.toml": "[project]\n"}
    assert [r[1] for r in tables(capsys, tmp_path, files)] == ["fail"]
    assert [r[1] for r in tables(capsys, tmp_path, files, toml)] == ["unresolved_ignored"]


@pytest.mark.parametrize("line", [
    "Never add `[tool.black]` to `pyproject.toml`.", "Do not add a `[tool.black]` table to `pyproject.toml`.",
    "There is no `[tool.black]` table in `pyproject.toml`.", "Don't add `[tool.black]` to `pyproject.toml`."])
def test_a_missing_table_the_sentence_denies_does_not_fail(tmp_path, capsys, line):
    # contract: "A `toml_table` or `dependency` claim that would be `fail` is `unresolved`"
    why = "pyproject.toml has no table [tool.black]; a negation stands before the span, so the line may not say it is there"
    assert on_line(capsys, tmp_path, line) == [("[tool.black]", "unresolved", why)]


@pytest.mark.parametrize("line", [
    "Set it in `[tool.black]` of `pyproject.toml`, not in `setup.cfg`.", "Do not use `tox.ini`. Use `[tool.black]` of `pyproject.toml`."])
def test_a_negation_after_the_span_or_in_another_sentence_leaves_the_fail(tmp_path, capsys, line):
    # contract: "stands anywhere before that occurrence of the span in its sentence on the same line"
    assert [row[:2] for row in on_line(capsys, tmp_path, line)] == [("[tool.black]", "fail")]


def test_a_removed_table_a_negated_line_names_still_regresses(tmp_path, capsys):
    # contract: "`--baseline` makes it `fail_regressed` when it resolved there"
    root = write_tree(tmp_path / "r", {"AGENTS.md": "Never edit `[tool.toy-ci]` of `pyproject.toml`.\n", "pyproject.toml": PYPROJECT})
    base = str(tmp_path / "base.json")
    scan(capsys, root, None, "--out", base)
    write_tree(root, {"pyproject.toml": PYPROJECT.replace("toy-ci", "ci")})
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", base)
    assert (code, [row[1] for row in rows(doc["data"])]) == (1, ["fail_regressed"])


@pytest.mark.parametrize("line", ["`[tool.toy-ci]` of `sub\\pyproject.toml`", "`[project]` in sub\\pyproject.toml",
                                  "`[tool.toy-ci]` of [it](sub\\pyproject.toml)"])
def test_a_toml_file_named_with_backslashes_is_not_taken_for_the_nearest_one(tmp_path, capsys, line):
    # contract: "A line that names a TOML file of another directory by a path with `\\` ... gives no claim"
    assert on_line(capsys, tmp_path, line, **{"sub/pyproject.toml": PYPROJECT}) == []


@pytest.mark.parametrize("line", ["`[tool.toy-ci]` of `.\\pyproject.toml`", "`[tool.toy-ci]`, not `sub\\requirements.txt`",
                                  "`[tool.toy-ci]` of `pyproject.toml`, copied to `sub\\pyproject.toml`"])
def test_a_backslash_that_names_no_other_toml_file_leaves_the_table_claim(tmp_path, capsys, line):
    assert [r[:2] for r in on_line(capsys, tmp_path, line)] == [("[tool.toy-ci]", "ok")]


@pytest.mark.parametrize("target, reason", [
    ("missing.toml", "links to nothing: real/missing.toml"), ("c.toml", "too many levels of symbolic links"),
    ("../../out.toml", "path escapes the repository"),
])
def test_a_link_below_a_link_to_a_directory_that_cannot_be_followed_is_unresolved(tmp_path, capsys, target, reason):
    # contract: "A file that is not TOML, is nested too deep or holds an integer of over 4300 digits, or that was not read"
    root = write_tree(tmp_path / "r", {"AGENTS.md": "- `[x]` of `link/c.toml`\n- `[project]` of `pyproject.toml`\n",
                                       "pyproject.toml": PYPROJECT, "real/keep": ""})
    try:
        (root / "real" / "c.toml").symlink_to(target)
        (root / "link").symlink_to("real", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted")
    got = {claim: (status, why) for claim, status, why in rows(scan(capsys, root, None)[1]["data"])}
    assert got["[project]"][0] == "ok"
    assert got["[x]"][0] == "unresolved" and got["[x]"][1].startswith("link/c.toml was not read (") and reason in got["[x]"][1]


@pytest.mark.parametrize("line, table, delete, status", [
    ("`[mytool]` of `pyproject.toml`", "[mytool]", False, "fail"),
    ("Set `[tool.toy]`.", "[tool.toy]", True, "fail_regressed"),
])
def test_a_table_the_baseline_resolved_still_fails_once_what_made_it_a_claim_is_gone(tmp_path, capsys, line, table, delete, status):
    # contract: "unless the `--baseline` report resolved the span" and "except that a span the `--baseline` report resolved is `unresolved`"
    root, base = tmp_path / "r", str(tmp_path / "base.json")
    write_tree(root, {"AGENTS.md": f"{line}\n", "pyproject.toml": f"{PYPROJECT}{table}\n"})
    assert scan(capsys, root, None, "--fail-on", "fail", "--out", base)[0] == 0
    if delete:
        (root / "pyproject.toml").unlink()
    else:
        write_tree(root, {"pyproject.toml": PYPROJECT})
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", base)
    assert (code, [r[:2] for r in rows(doc["data"])]) == (1, [(table, status)])


def test_a_negated_table_hides_no_affirmative_one_on_the_same_line(tmp_path, capsys):
    # contract: "stands anywhere before that occurrence of the span in its sentence"
    got = on_line(capsys, tmp_path, "Never add `[tool.black]`. Set `[tool.black]` of `pyproject.toml`.")
    assert [row[1] for row in got] == ["unresolved", "fail"]


@pytest.mark.parametrize("line", [
    "Never add [guide](\tg.md) `[tool.black]` of `pyproject.toml`.", "Never add [guide]() `[tool.black]` of `pyproject.toml`.",
    "Never add [guide]( \t) `[tool.black]` of `pyproject.toml`.", "Never add [g](<x) `[tool.black]` of `pyproject.toml`.\n\n[g]: g.md",
])
def test_a_link_hides_nothing_of_the_prose_before_it(tmp_path, capsys, line):
    # contract: only what a link does not show, its destination and title, is left out of the prose
    got = on_line(capsys, tmp_path, line, **{"g.md": ""})
    assert [row[1] for row in got] == ["unresolved"]


@pytest.mark.parametrize("ignore, status", [
    (None, "fail"), ('[[ignore]]\nkind = "toml_table"\npattern = "*mytool*"\nreason = "x"\n', "unresolved_ignored")])
def test_a_table_that_failed_or_was_ignored_stays_a_claim_under_the_next_baseline(tmp_path, capsys, ignore, status):
    # contract: "or holds as failed or ignored"
    root = write_tree(tmp_path / "r", {"AGENTS.md": "`[mytool]` of `pyproject.toml`\n", "pyproject.toml": PYPROJECT + "[mytool]\n"})
    first, second = str(tmp_path / "a.json"), str(tmp_path / "b.json")
    scan(capsys, root, None, "--out", first)
    write_tree(root, {"pyproject.toml": PYPROJECT})
    scan(capsys, root, ignore, "--baseline", first, "--out", second)
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", second)
    assert [r[:2] for r in rows(doc["data"])] == [("[mytool]", status)]
    assert (code, doc["data"]["baseline"]["fixed"], doc["data"]["baseline"]["new"]) == (0, 0, 0)
