# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Markdown claim locations use source-file lines, not Unicode separators."""

import pytest

from dokimi.repos.l0.markdown import split
from dokimi.repos.l0.typecheck import _claims


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"])
def test_unicode_separators_do_not_shift_markdown_claims(separator):
    text = f"Intro{separator}continued\n[link](missing.md) and `src/missing.py`\n```bash\nmake missing\n```\n"
    pieces = split(text)
    assert [(n, target) for n, target, _ in pieces.links] == [(2, "missing.md")]
    assert [(n, span) for n, span, _ in pieces.spans] == [(2, "src/missing.py")]
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(3, "bash", [(4, "make missing")])]


def test_unicode_separator_preserves_fence_matching_with_physical_locations():
    pieces = split("prose\u2028```bash\n[link](missing.md)\n")
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(1, "bash", [(2, "[link](missing.md)")])]
    assert pieces.links == []


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_scan_keeps_physical_line_numbers_after_unicode_separator(tmp_path, newline):
    from dokimi.repos import parse_manifest
    from dokimi.repos.l0 import scan_repo
    from dokimi.repos.source import WorkTree
    from tests.test_repo_l0 import MANIFEST, _repo

    guidance = newline.join(["Intro\u2028continued", "[link](missing.md)", "Paths: `src/missing.py`", ""])
    _repo(tmp_path, {"AGENTS.md": guidance, "src/keep.py": "", "CONTRIBUTING.md": ""})
    result = scan_repo(WorkTree(tmp_path), parse_manifest(MANIFEST))
    claims = {(c["kind"], c["claim"]): c["line"] for c in result["claims"]}
    assert claims[("link", "missing.md")] == 2
    assert claims[("path", "src/missing.py")] == 3


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_fences_keep_physical_newlines_and_trailing_blank_line(newline):
    pieces = split(newline.join(["intro", "```bash", "make all", "", ""]))
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(2, "bash", [(3, "make all"), (4, "")])]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"])
def test_unicode_separator_preserves_closing_fences_and_reference_definitions(separator):
    pieces = split(f"```bash\nmake all\n```{separator}Then run this\nSee [docs](missing.md).\n"
                   f"[x]: other.md{separator}more text\n")
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(1, "bash", [(2, "make all")])]
    assert [(n, target) for n, target, _ in pieces.links] == [(4, "missing.md"), (5, "other.md")]


def test_unicode_separator_preserves_span_and_info_string_matching():
    pieces = split("`src/keep.py\u2028and src/missing.py`\n```\u2028bash\nmake all\n```\n")
    assert pieces.spans == []
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(2, "", [(2, "bash"), (3, "make all")])]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_unicode_separator_preserves_blank_fenced_segments(separator, newline):
    pieces = split(newline.join(["```bash", f"make all{separator}", "```", ""]))
    assert [(f.line, f.lang, f.lines) for f in pieces.fences] == [(1, "bash", [(2, "make all"), (2, "")])]


@pytest.mark.parametrize(("code_line", "claimed"), [(3, 5), (0, 3)])
def test_a_python_fence_error_is_claimed_on_its_physical_line(code_line, claimed):
    text = "# Toy\n\n```python\nimport json\u2028x = 1\nprint(json.dumps(1).nosuch())\n```\n"
    fence = split(text).fences[0]
    added = []

    class Scan:
        def add(self, *claim):
            added.append(claim)

    errors = {0: [(code_line, '"str" has no attribute "nosuch"')]}
    _claims(Scan(), "mypy", [("AGENTS.md", fence, "")], errors, set())
    assert [(c[1], c[4]) for c in added] == [(claimed, "fail")]


@pytest.mark.parametrize(("code_line", "claimed"), [(1, 1), (2, 2), (3, 4)])
def test_code_after_a_separator_on_the_opening_line_is_claimed_on_that_line(code_line, claimed):
    fence = split("```python\u2028import json\nx = 1\n```\n").fences[0]
    assert (fence.line, fence.lines) == (1, [(1, "import json"), (2, "x = 1")])
    added = []

    class Scan:
        def add(self, *claim):
            added.append(claim)

    _claims(Scan(), "mypy", [("AGENTS.md", fence, "")], {0: [(code_line, "boom")]}, set())
    assert [c[1] for c in added] == [claimed]


def _fences(text):
    return [(f.line, f.lang, f.lines) for f in split(text).fences]


def _links(text):
    return [(n, target) for n, target, _ in split(text).links]


def test_a_link_inside_a_quoted_fence_is_not_a_link():
    """#1672: the fence of a block quote is code, as `fenced_view` reads it."""
    text = "> ```markdown\n> [example](missing.md)\n> ```\n\n[real](also-missing.md)\n"
    assert _fences(text) == [(1, "markdown", [(2, "[example](missing.md)")])]
    assert _links(text) == [(5, "also-missing.md")]


def test_a_quoted_fence_ends_with_its_quote_and_is_kept():
    text = "> ```\n> example\n\n[real](missing.md)\n"
    assert _fences(text) == [(1, "", [(2, "example")])]
    assert _links(text) == [(4, "missing.md")]


def test_a_nested_quoted_fence_ends_at_a_line_of_a_lower_depth_which_is_read_as_prose():
    text = "> > ```sh\n> > make a\n> [real](missing.md)\n"
    assert _fences(text) == [(1, "sh", [(2, "make a")])]
    assert _links(text) == [(3, "missing.md")]


def test_a_line_that_ends_a_quoted_fence_can_open_another_fence():
    text = "> ```sh\n> make a\n```bash\nmake b\n```\n"
    assert _fences(text) == [(1, "sh", [(2, "make a")]), (3, "bash", [(4, "make b")])]


def test_a_deeper_marker_and_a_bare_marker_inside_a_quoted_fence_are_content():
    assert _fences("> ```\n> > x\n>\n> y\n> ```\n") == [(1, "", [(2, "> x"), (3, ""), (4, "y")])]


@pytest.mark.parametrize(("text", "lines"), [
    ("> ~~~sh\n> make a\n> ~~~\n", [(2, "make a")]),
    ("> ~~~~\n> a\n> ~~~\n> b\n> ~~~~~\n", [(2, "a"), (3, "~~~"), (4, "b")]),
    ("> ```\n> a\n> ````\n[link](x.md)\n", [(2, "a")]),
], ids=["tilde", "shorter-run-is-content", "closed-by-a-longer-run"])
def test_a_quoted_fence_closes_by_the_rule_of_a_top_level_one(text, lines):
    assert [f.lines for f in split(text).fences] == [lines]


def test_a_quoted_closing_line_with_text_after_the_run_is_content():
    assert _fences("> ~~~\n> ~~~ x\n> y\n> ~~~\n") == [(1, "", [(2, "~~~ x"), (3, "y")])]


def test_a_tilde_fence_may_have_a_backtick_in_its_info_string():
    assert _fences("> ~~~ a`b`\n> x\n> ~~~\n") == [(1, "a", [(2, "x")])]


def test_a_quoted_line_with_a_backtick_in_the_info_string_opens_nothing():
    text = "> ``` not a fence ``` text\n> [x](missing.md)\n"
    assert split(text).fences == []
    assert _links(text) == [(2, "missing.md")]


def test_a_top_level_fence_keeps_its_quote_lines_as_they_are():
    assert _fences("```\n> x\n> > y\n```\n") == [(1, "", [(2, "> x"), (3, "> > y")])]


def test_a_quote_with_no_fence_is_prose():
    text = "> see [x](missing.md) and `a.py`\n"
    assert _links(text) == [(1, "missing.md")]
    assert [(n, s) for n, s, _ in split(text).spans] == [(1, "a.py")]


def test_scan_reads_a_quoted_fence_as_code(tmp_path):
    """#1672: no link claim comes from a quoted fence, and its `sh` commands are checked."""
    from dokimi.repos import parse_manifest
    from dokimi.repos.l0 import scan_repo
    from dokimi.repos.source import WorkTree
    from tests.test_repo_l0 import MANIFEST, _repo

    guidance = "> ```sh\n> make ghost\n> [example](missing.md)\n> ```\n\n[real](gone.md)\n"
    _repo(tmp_path, {"AGENTS.md": guidance, "Makefile": "all:\n\techo all\n", "CONTRIBUTING.md": ""})
    result = scan_repo(WorkTree(tmp_path), parse_manifest(MANIFEST))
    claims = {(c["kind"], c["claim"]): c["line"] for c in result["claims"] if c["file"] == "AGENTS.md"}
    assert claims[("make_target", "ghost")] == 2
    assert claims[("link", "gone.md")] == 6
    assert ("link", "missing.md") not in claims
