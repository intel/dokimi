# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2250: `repo scan` reads a link and a path in a code span where CommonMark reads them, as markdown-it-py does
(docs/repo-evaluation-contract.md, the generic adapter: Markdown links and paths in code spans, outside code)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.markdown import split
from dokimi.repos.l0.markdown_masks import masked

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\n"
KEPT = "\n\nKept: [g](docs/guide.md) and `docs/guide.md`.\n"


def _scan(capsys, tmp_path: Path, agents: str) -> tuple[list[tuple], int]:
    """The `link` and `path` claims of `repo scan --json --fail-on fail` on a repository with ``agents`` as its AGENTS.md."""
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
    data = json.loads(capsys.readouterr().out)["data"]
    return [(c["line"], c["kind"], c["claim"], c["status"]) for c in data["claims"] if c["kind"] in ("link", "path")], code


def _kept(line: int) -> list[tuple]:
    return [(line, "link", "docs/guide.md", "ok"), (line, "path", "docs/guide.md", "ok")]


@pytest.mark.parametrize("text", [
    "Text.\n\n    [x](docs/missing.md) and `docs/missing.md`",
    "Text.\n\n\t[x](docs/missing.md) and `docs/missing.md`",
    "- An item.\n\n      [x](docs/missing.md) and `docs/missing.md`",
    "> Quoted.\n>\n>     [x](docs/missing.md) and `docs/missing.md`",
], ids=["four-spaces", "tab", "under-a-list-item", "in-a-quote"])
def test_indented_code_holds_no_link_and_no_path(capsys, tmp_path, text):
    """#2245: CommonMark reads a line indented four columns after a paragraph, or under an item or a quote, as indented code."""
    claims, code = _scan(capsys, tmp_path, text + KEPT)
    assert claims == _kept(text.count("\n") + 3)
    assert code == 0


@pytest.mark.parametrize("text", [
    "Read `[x](docs/missing.md)`.",
    "Read ``[x](docs/missing.md)``.",
    "Read ```[x](docs/missing.md)``` here.",
    "Read `` a`[x](docs/missing.md)` `` here.",
    "Read `` `docs/missing.md` `` here.",
    "Read ``docs/missing.md`` here.",
    "# Read ``[x](docs/missing.md)`` #",
    "- Read ``[x](docs/missing.md)``.",
    "Read `a``[x](docs/missing.md)` here.",
    "Read `[x](docs/missing.md)\nover a line end` here.",
], ids=["one-backtick", "two-backticks", "three-backticks", "a-backtick-inside", "a-span-inside",
        "a-path-in-two-backticks", "in-a-heading", "in-a-list-item", "a-backtick-run-in-one-backtick", "over-a-line-end"])
def test_a_code_span_of_any_length_holds_no_link_and_no_path(capsys, tmp_path, text):
    """#2245: the text of a code span is code whatever its backtick run; only a span of one backtick is read as a path."""
    claims, code = _scan(capsys, tmp_path, text + KEPT)
    assert claims == _kept(text.count("\n") + 3)
    assert code == 0


def test_a_code_span_in_the_alt_text_of_an_image_blanks_nothing_else(capsys, tmp_path):
    """#2245: markdown-it reads an image's alt text as a string of its own; a span there is left as written (a shape the
    fix leaves out), and its place in that string blanks nothing of the line."""
    claims, code = _scan(capsys, tmp_path, "[y](docs/missing.md) and ![``b``](docs/guide.md)\n")
    assert claims == [(1, "link", "docs/missing.md", "fail"), (1, "link", "docs/guide.md", "ok")]
    assert code == 1


def test_masked_keeps_the_length_and_every_line_end():
    """#2245: `split` reads the masked text line for line with the text, so blanking keeps every line end
    `str.splitlines` cuts at, also one inside indented code or a code span."""
    text = "Text.\r\n\r\n    [x](a.md)\fmore\u2028and\x85end\rRead ``b\x1cc`` and `d`.\n"
    assert masked(text) == "Text.\r\n\r\n(<(<(<(<(<(<(\f(<(<\u2028<(<\x85<(<\rRead (<(\x1c(<( and `d`.\n"


def test_a_nul_in_the_line_does_not_unblank_its_code():
    """#2245: markdown-it reads a NUL as U+FFFD; the line is still found, so the span on it is blanked."""
    assert split("Read ``[x](docs/missing.md)`` \x00 here.\n").links == []


@pytest.mark.parametrize("text", [
    "See <https://example.invalid/[x](docs/missing.md)>.",
    "See <https://example.invalid/`docs/missing.md`>.",
    'See <a title="[x](docs/missing.md)">the page</a>.',
    "See <!-- [x](docs/missing.md) --> here.",
    "See <!-- a comment\nover two lines: [x](docs/missing.md) --> here.",
    "<!-- [x](docs/missing.md) and `docs/missing.md` -->",
    "<div>\n[x](docs/missing.md) and `docs/missing.md`\n</div>",
], ids=["autolink", "a-span-in-an-autolink", "html-attribute", "html-comment", "html-comment-over-two-lines",
        "html-comment-block", "html-block"])
def test_an_autolink_and_raw_html_hold_no_link_and_no_path(capsys, tmp_path, text):
    """#2246: CommonMark reads an autolink as one URI and raw HTML as HTML, so a link or a span written inside is neither."""
    claims, code = _scan(capsys, tmp_path, text + KEPT)
    assert claims == _kept(text.count("\n") + 3)
    assert code == 0


def test_a_link_next_to_an_autolink_is_still_read(capsys, tmp_path):
    """#2246: blanking an autolink and a tag leaves the link and the span after them on the same line claims."""
    claims, code = _scan(capsys, tmp_path, "See <https://example.invalid/a> and [x](docs/missing.md) and <b>`docs/guide.md`</b>.\n")
    assert claims == [(1, "link", "docs/missing.md", "fail"), (1, "path", "docs/guide.md", "ok")]
    assert code == 1


def test_a_blanked_tag_inside_a_broken_angle_bracket_destination_makes_no_link(capsys, tmp_path):
    """#2246: `<docs/missing.md <id> >` is no destination (it holds a `<`); blanking the tag inside it must not make it one."""
    claims, code = _scan(capsys, tmp_path, "See [c](<docs/missing.md <id> >) here.\n")
    assert claims == []
    assert code == 0


def test_a_blanked_span_inside_a_broken_angle_bracket_destination_makes_no_link(capsys, tmp_path):
    """#2245: `<docs/missing.md ``<`` >` is no destination (it holds a `<`); blanking the span inside it must not make it one."""
    claims, code = _scan(capsys, tmp_path, "See [c](<docs/missing.md ``<`` >) here.\n")
    assert claims == []
    assert code == 0


def test_a_span_of_one_backtick_next_to_a_longer_one_is_still_read(capsys, tmp_path):
    """#2245: blanking a span of two backticks leaves the span of one backtick beside it a path claim, with its own text."""
    claims, code = _scan(capsys, tmp_path, "Read ``a`` and `docs/missing.md` and `` b ``.\n")
    assert claims == [(1, "path", "docs/missing.md", "fail")]
    assert code == 1


def test_a_span_on_an_indented_line_of_a_paragraph_is_blanked_in_its_own_place(capsys, tmp_path):
    """#2245: the third line of a paragraph, indented three spaces, is found after the line ends before it and past its
    indentation, so the span of two backticks there is blanked and the span of one backtick beside it is read."""
    claims, code = _scan(capsys, tmp_path, "Text\nmore\n   ``[x](docs/gone.md)`` `docs/missing.md`\n")
    assert claims == [(3, "path", "docs/missing.md", "fail")]
    assert code == 1
