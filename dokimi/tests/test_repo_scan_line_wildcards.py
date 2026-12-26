# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2136: the match of a wildcard name is looked up in the files its line names first, and its reason names the file.

Each test checks the ``*`` wildcard paragraph of §8 in ``docs/repo-evaluation-contract.md``.
"""

from __future__ import annotations

import pytest

from dokimi.repos.l0 import core
from tests.identifier_scan import scan_claims

LINE = "Each `time_*` method of `benchmarks/bench.py` warms up in `setup`.\n"
UTIL = {"other/util.py": "time_budget = 1\n"}
ELSEWHERE = "`time_*` matches `time_budget` in other/util.py"


def _why(tmp_path, capsys, files: dict[str, str]) -> str:
    code, claims = scan_claims(tmp_path, capsys, files)
    assert (code, [(c, s) for c, s, _ in claims]) == (0, [("time_*", "ok")])
    return claims[0][2]


@pytest.mark.parametrize("line", [LINE, "In `benchmarks/bench.py`, each `time_*` method is timed.\n"], ids=["pattern-first", "path-first"])
def test_a_match_in_the_file_the_line_names_comes_before_one_elsewhere(tmp_path, capsys, line):
    files = {**UTIL, "AGENTS.md": line, "benchmarks/bench.py": "def time_fft(): pass\n"}
    assert _why(tmp_path, capsys, files) == "`time_*` matches `time_fft` in benchmarks/bench.py"


def test_a_match_only_elsewhere_stays_ok_and_says_the_named_file_has_none(tmp_path, capsys):
    """The issue's tree: the line may name the file for another reason, so the claim does not fail."""
    files = {**UTIL, "AGENTS.md": LINE, "benchmarks/bench.py": "def track_fft(): pass\n"}
    assert _why(tmp_path, capsys, files) == f"{ELSEWHERE}, not in benchmarks/bench.py, which the line names"


@pytest.mark.parametrize(("span", "files", "why"), [
    ("benchmarks/", {"benchmarks/sub/b.py": "time_z = 1\n"}, "`time_*` matches `time_z` in benchmarks/sub/b.py"),
    ("benchmarks/", {"benchmarks/b.py": "x = 1\n", "benchmarks_old/b.py": "time_a = 1\n"},
     "`time_*` matches `time_a` in benchmarks_old/b.py, not in benchmarks, which the line names"),
    ("bench.py", {"deep/bench.py": "time_z = 1\n"}, "`time_*` matches `time_z` in deep/bench.py"),
    ("sub/bench.py", {"deep/sub/bench.py": "time_z = 1\n"}, "`time_*` matches `time_z` in deep/sub/bench.py"),
    ("bench*.py", {"bench_a.py": "x = 1\n"}, ELSEWHERE),
    ("{a,b}.py", {"a.py": "x = 1\n", "b.py": "x = 1\n"}, ELSEWHERE),
    ("out/gone.py", {}, ELSEWHERE),
    ("notes/a.md", {"notes/a.md": "time_z\n"}, ELSEWHERE),
], ids=["directory", "directory-of-no-match", "bare-name", "suffix", "glob", "brace", "unresolved", "doc"])
def test_what_a_line_names(tmp_path, capsys, span, files, why):
    assert _why(tmp_path, capsys, {**UTIL, "AGENTS.md": f"Each `time_*` of `{span}` runs.\n", **files}) == why


def test_a_file_behind_a_link_to_a_directory_is_the_file_it_names(tmp_path, capsys):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real", target_is_directory=True)
    files = {**UTIL, "real/bench.py": "time_z = 1\n"}
    assert _why(tmp_path, capsys, {**files, "AGENTS.md": "Each `time_*` of `link/bench.py`.\n"}) == "`time_*` matches `time_z` in real/bench.py"
    assert _why(tmp_path, capsys, {**files, "AGENTS.md": "Each `time_*` of `link/`.\n"}) == "`time_*` matches `time_z` in real/bench.py"


def test_several_named_files_are_all_looked_in_and_all_named(tmp_path, capsys):
    agents = "The `time_*` of `a.py` and `b.py`.\n"
    assert _why(tmp_path / "x", capsys, {**UTIL, "AGENTS.md": agents, "a.py": "x = 1\n", "b.py": "time_z = 1\n"}) \
        == "`time_*` matches `time_z` in b.py"
    assert _why(tmp_path / "y", capsys, {**UTIL, "AGENTS.md": agents, "a.py": "x = 1\n", "b.py": "x = 1\n"}) \
        == f"{ELSEWHERE}, not in a.py, b.py, which the line names"
    four = {"AGENTS.md": "The `time_*` of `a.py`, `b.py`, `c.py` and `d.py`.\n", **{f"{n}.py": "x = 1\n" for n in "abcd"}}
    assert _why(tmp_path / "z", capsys, {**UTIL, **four}) == f"{ELSEWHERE}, not in a.py, b.py, c.py, which the line names"


def test_a_file_another_line_or_another_guidance_file_names_is_not_the_lines(tmp_path, capsys):
    files = {**UTIL, "AGENTS.md": "Each `time_*` runs.\n\nSee `bench.py`.\n", "bench.py": "time_z = 1\n", "sub/AGENTS.md": "See `bench.py`.\n"}
    assert _why(tmp_path, capsys, files) == ELSEWHERE


def test_a_match_only_a_comment_has_stays_ok_and_names_its_line(tmp_path, capsys):
    files = {"AGENTS.md": LINE, "benchmarks/bench.py": "x = 1\n# time_fft\n"}
    assert _why(tmp_path / "a", capsys, files) == "`time_*` matches `time_fft` in a comment, benchmarks/bench.py:2"
    assert _why(tmp_path / "b", capsys, {"AGENTS.md": LINE, "benchmarks/bench.py": "x = 1\n", "o.py": "# time_fft\n"}) \
        == "`time_*` matches `time_fft` in a comment, o.py:1, not in benchmarks/bench.py, which the line names"


@pytest.mark.parametrize(("files", "why"), [
    ({"bench.py": "x = 1\n# time_fft\n", "o.py": "time_fft = 1\n"}, "`time_*` matches `time_fft` in a comment, bench.py:2"),
    ({"bench.py": "x = 1\n# time_fft\n", "a.py": "# time_fft\n"}, "`time_*` matches `time_fft` in a comment, bench.py:2"),
    ({"bench.py": "# time_fft\n", "a.py": "time_budget = 1\n# time_fft\n"}, "`time_*` matches `time_fft` in a comment, bench.py:1"),
    ({"bench.py": "# time_a\ntime_b = 1\n"}, "`time_*` matches `time_b` in bench.py"),
    ({"bench.py": "# time_b\n# time_a\n# time_a\n"}, "`time_*` matches `time_a` in a comment, bench.py:2"),
], ids=["code-elsewhere", "comment-in-an-earlier-file", "a-file-of-such-words-only", "code-before-comment", "first-word-first-line"])
def test_a_comment_of_the_named_file_counts_whatever_other_files_have(tmp_path, capsys, files, why):
    assert _why(tmp_path, capsys, {"AGENTS.md": "Each `time_*` of `bench.py`.\n", **files}) == why


def test_the_line_lookup_changes_reasons_only(tmp_path, capsys, monkeypatch):
    files = {**UTIL, "AGENTS.md": "`gone_*`, `time_*` and `time_budget` of `bench.py`.\n", "bench.py": "time_fft = 1\n"}
    code, claims = scan_claims(tmp_path / "with", capsys, files)
    monkeypatch.setattr(core, "name_files", lambda scan, file: None)
    plain_code, plain = scan_claims(tmp_path / "without", capsys, files)
    assert (code, [c[:2] for c in claims]) == (plain_code, [c[:2] for c in plain])
    assert [c[2] for c in claims if c not in plain] == ["`time_*` matches `time_fft` in bench.py"]


def test_a_plain_name_beside_a_path_keeps_its_reason(tmp_path, capsys):
    files = {**UTIL, "AGENTS.md": "`time_budget` of `bench.py`.\n", "bench.py": "x = 1\n"}
    assert scan_claims(tmp_path, capsys, files) == (0, [("time_budget", "ok", "`time_budget` found in tracked non-doc files")])


@pytest.mark.parametrize(("name", "words", "why"), [
    ("item_t*", "item_t = item_tag = 1\n", "`item_t*` matches `item_tag` in b.py"),
    ("item_*", "item_ = 1\n", "`item_*` not found in tracked non-doc files (no word matches it)"),
], ids=["a-match-comes-first", "no-pointer-after-an-underscore"])
def test_when_a_trailing_star_is_no_pointer(tmp_path, capsys, name, words, why):
    assert scan_claims(tmp_path, capsys, {"AGENTS.md": f"Each `{name}`.\n", "b.py": words})[1][0][2] == why


def test_a_pointer_and_a_pattern_of_a_type_keep_their_verdicts_beside_a_path(tmp_path, capsys):
    agents = "`my_struct_t*`, `Widget::dr*` and `gone_*` of `a.c`.\n"
    files = {"AGENTS.md": agents, "a.c": "int x;\n", "b.h": "typedef struct { int x; } my_struct_t;\nstruct Widget { int draw; };\n"}
    assert scan_claims(tmp_path, capsys, files) == (1, [
        ("my_struct_t*", "ok", "`my_struct_t*` reads as a pointer to `my_struct_t`, found in tracked non-doc files"),
        ("Widget::dr*", "ok", "`Widget::dr*` matches `draw` in b.h"),
        ("gone_*", "fail", "`gone_*` not found in tracked non-doc files (no word matches it)")])
