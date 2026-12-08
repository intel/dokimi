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


def test_path_notation_example_preserves_actual_claims(tmp_path):
    """Contract §8 exempts a hypothetical prefix illustration and checks the other paths."""
    from tests.test_repo_l0_cases import _scan

    text = ("For example, the kit `scripts/demo.py` would be referenced as `kit/scripts/demo.py`. "
            "Open `scripts/demo.py`.\n"
            "For instance, run `scripts/also-missing.py`.\n"
            "For example, `scripts/input.py` could be written as `elsewhere/output.py`.\n")
    result = _scan(tmp_path, text, {"scripts/exists.py": ""})
    claims = [(c["line"], c["claim"]) for c in result["claims"] if c["kind"] == "path"]
    assert claims == [(1, "scripts/demo.py"), (2, "scripts/also-missing.py"),
                      (3, "scripts/input.py"), (3, "elsewhere/output.py")]


def test_a_code_span_of_only_spaces_is_no_path_claim():
    """repo-evaluation-contract.md: a blank code span names no path."""
    assert [span for _, span, _ in split("Run ` ` then `src/a.py`.\n").spans] == ["src/a.py"]


def test_path_notation_example_needs_the_same_case_after_the_prefix():
    """``Input.py`` written as ``kit/scripts/input.py`` is a different path on a case-sensitive filesystem."""
    text = "For example, `scripts/Input.py` would be referenced as `kit/scripts/input.py`.\n"
    assert [span for _, span, _ in split(text).spans] == ["scripts/Input.py", "kit/scripts/input.py"]
    same = "For example, `scripts/input.py` would be referenced as `kit/scripts/input.py`.\n"
    assert split(same).spans == []


def test_path_notation_example_needs_a_directory_prefix_not_a_url():
    """contract §8: the example adds a directory prefix; a deployed URL of the path is no such example, so the local
    path stays a claim."""
    text = "For example, `docs/guide.md` would be referenced as `https://docs.example.com/docs/guide.md`.\n"
    assert [span for _, span, _ in split(text).spans] == ["docs/guide.md", "https://docs.example.com/docs/guide.md"]


def test_path_notation_example_still_names_the_workflow_of_a_version_claim(tmp_path):
    """contract §8 exempts the pair from path claims only: the line's Python range is still checked against the
    workflow the example names."""
    from tests.test_repo_l0_cases import _scan, _verdicts, _wf

    agents = ("For example, `.github/workflows/ci.yml` would be referenced as `kit/.github/workflows/ci.yml`; "
              "this workflow tests Python 3.11-3.13.\n")
    got = _verdicts(_scan(tmp_path, agents, _wf("{python: ['3.12']}")))
    assert got.get(("python_versions", "Python 3.11-3.13")) == "fail"
    assert not any(kind == "path" and "ci.yml" in claim for kind, claim in got)
