# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1672: the L0 Markdown reader reads a fenced block in a block quote as code."""

import pytest

from dokimi.repos.l0.markdown import split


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


def test_a_quoted_run_indented_four_columns_opens_no_fence():
    text = ">     ~~~sh\n>     example\n>\n> [policy](missing.md)\n"
    assert split(text).fences == []
    assert _links(text) == [(4, "missing.md")]


def test_a_quoted_run_indented_four_columns_does_not_close_a_fence():
    text = "> ```\n> x\n>     ```\n> [p](m.md)\n> ```\n[real](missing.md)\n"
    assert _fences(text) == [(1, "", [(2, "x"), (3, "    ```"), (4, "[p](m.md)")])]
    assert _links(text) == [(6, "missing.md")]


def test_a_quoted_run_indented_three_columns_still_opens_and_closes():
    assert _fences(">    ```\n> x\n>    ```\n") == [(1, "", [(2, "x")])]


def test_a_top_level_run_indented_four_columns_is_indented_code_too():
    # Test-narrowed: renamed from test_the_four_column_rule_is_for_a_quote_only_a_top_level_run_reads_as_before; markdown-it reads the run as indented code, so it opens no fence (#2245)
    assert _fences("    ```\n    x\n    ```\n") == []


def test_a_top_level_fence_keeps_its_quote_lines_as_they_are():
    assert _fences("```\n> x\n> > y\n```\n") == [(1, "", [(2, "> x"), (3, "> > y")])]


def test_spaces_then_a_tab_after_the_marker_count_to_a_tab_stop_so_the_run_opens_no_fence():
    text = ">    \t~~~sh\n>    \texample\n>\n> [policy](missing.md)\n"
    assert split(text).fences == []
    assert _links(text) == [(4, "missing.md")]


def test_spaces_then_a_tab_after_the_marker_count_to_a_tab_stop_so_the_run_closes_no_fence():
    text = "> ```\n> x\n>   \t```\n> [p](m.md)\n> ```\n"
    assert _fences(text) == [(1, "", [(2, "x"), (3, "  \t```"), (4, "[p](m.md)")])]
    assert _links(text) == []


def test_a_tab_after_the_marker_short_of_four_columns_still_opens_and_closes():
    assert _fences("> \t```sh\n> make a\n> \t```\n") == [(1, "sh", [(2, "make a")])]


def test_a_tab_before_the_marker_is_no_quote_so_its_fence_run_hides_no_link():
    """A tab is four columns: a tab and `>` after a paragraph line is paragraph text, as the reference reads it."""
    text = "Run the checks before a push.\n\t> ```sh\n\t> see [guide](gone.md) first\n"
    assert split(text).fences == []
    assert _links(text) == [(3, "gone.md")]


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
