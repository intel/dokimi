# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2250: `repo scan` reads a link and a path in a code span where CommonMark reads them, as markdown-it-py does
(docs/repo-evaluation-contract.md, the generic adapter: Markdown links and paths in code spans, outside code)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.external.skill_markdown import link_pieces
from dokimi.external.validate import _link_files
from dokimi.markdown_escapes import decoded
from dokimi.repos.l0.markdown import split
from dokimi.repos.l0.markdown_masks import masked, shown

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\n"
KEPT = "\n\nKept: [g](docs/guide.md) and `docs/guide.md`.\n"


def _scan(capsys, tmp_path: Path, agents: str, files: tuple[str, ...] = ()) -> tuple[list[tuple], int]:
    """The `link` and `path` claims of `repo scan --json --fail-on fail` on a repository with ``agents`` as its AGENTS.md."""
    root = tmp_path / "repo"
    (root / ".github/dokimi").mkdir(parents=True)
    (root / ".github/dokimi/repo.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/guide.md").write_text("# Guide\n", encoding="utf-8")
    (root / "AGENTS.md").write_text(agents, encoding="utf-8")
    for name in files:
        (root / name).write_text("x\n", encoding="utf-8")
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


def test_a_fence_indented_four_columns_is_indented_code_and_opens_no_fence(capsys, tmp_path):
    """#2245: a ``` line indented four columns after a blank line is indented code, so it opens no fence that would hold
    the rest of the file; one under a list item, in the item's content, still opens one."""
    text = "Text\n\n    ```\n    rm -rf build\n\nSee [x](docs/missing.md) and `docs/missing.md`.\n"
    assert split(text).fences == []
    claims, code = _scan(capsys, tmp_path, text)
    assert claims == [(6, "link", "docs/missing.md", "fail"), (6, "path", "docs/missing.md", "fail")]
    assert code == 1
    assert [(f.line, f.lang) for f in split("- An item.\n\n    ```bash\n    make\n    ```\n").fences] == [(3, "bash")]


@pytest.mark.parametrize("text", [
    "Text\n    ```\n    rm -rf build\n\nSee [x](docs/missing.md) and `docs/missing.md`.\n",
    "Text\n\t```\n    rm -rf build\n\nSee [x](docs/missing.md) and `docs/missing.md`.\n",
    "Text\n\u00a0```\n    rm -rf build\n\nSee [x](docs/missing.md) and `docs/missing.md`.\n",
], ids=["spaces", "tab", "no-break-space"])
def test_a_fence_indented_four_columns_right_after_a_paragraph_line_opens_no_fence(capsys, tmp_path, text):
    """#2245: with no blank line the ``` four columns in is paragraph text, and a fence takes at most three columns."""
    assert split(text).fences == []
    claims, code = _scan(capsys, tmp_path, text)
    assert claims == [(5, "link", "docs/missing.md", "fail"), (5, "path", "docs/missing.md", "fail")]
    assert code == 1


def test_a_fence_that_follows_a_paragraph_line_within_three_columns_still_opens(capsys, tmp_path):
    assert [(f.line, f.lang) for f in split("Text\n   ```bash\n   make\n   ```\n").fences] == [(2, "bash")]


def test_the_link_files_of_a_skill_keep_the_skill_dir_prefix_of_a_decoded_destination():
    """#2278: a link through ``${CLAUDE_SKILL_DIR}/`` keeps the prefix, also when the destination is escaped or percent-encoded."""
    markdown = "[a](${CLAUDE_SKILL_DIR}/refs/a.md) [b](refs/b.md) [c](${CLAUDE_SKILL_DIR}/%72efs/c.md) [d](<${CLAUDE_SKILL_DIR}/refs/d.md>)"
    assert _link_files(markdown) == [
        "${CLAUDE_SKILL_DIR}/refs/a.md", "refs/b.md", "${CLAUDE_SKILL_DIR}/refs/c.md", "${CLAUDE_SKILL_DIR}/refs/d.md"]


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


@pytest.mark.parametrize("text", [
    "> " * 25 + "``[x](docs/missing.md)``",
    "> " * 25 + "    [x](docs/missing.md)",
    "> " * 25 + "<!-- [x](docs/missing.md) -->",
    "> " * 25 + "<https://example.invalid/[x](docs/missing.md)>",
    "".join(" " * (2 * k) + "- Item.\n" for k in range(12)) + "\n" + " " * 24 + "``[x](docs/missing.md)``",
], ids=["quoted-code-span", "quoted-indented-code", "quoted-comment", "quoted-autolink", "code-span-in-a-list"])
def test_what_is_blanked_is_read_as_deep_as_the_skill_checks_read_fences(capsys, tmp_path, text):
    """docs/repo-evaluation-contract.md, the generic adapter: 100 levels of nesting are read, not markdown-it's 20."""
    claims, code = _scan(capsys, tmp_path, text + KEPT)
    assert claims == _kept(text.count("\n") + 3)
    assert code == 0


def test_a_code_span_in_the_alt_text_of_an_image_blanks_nothing_else(capsys, tmp_path):
    """#2245: markdown-it reads an image's alt text as a string of its own; a span there is blanked at its place in the
    line, and nothing else of the line is."""
    claims, code = _scan(capsys, tmp_path, "[y](docs/missing.md) and ![``b``](docs/guide.md)\n")
    assert claims == [(1, "link", "docs/missing.md", "fail"), (1, "link", "docs/guide.md", "ok")]
    assert code == 1


@pytest.mark.parametrize("text", [
    "![a `` `docs/missing.md` `` b](docs/guide.md)",
    "[![a `` `docs/missing.md` `` b](docs/guide.md)](docs/guide.md)",
    "![x ![a `` `docs/missing.md` `` b](docs/guide.md) y](docs/guide.md)",
], ids=["in-the-alt-text", "in-an-image-in-a-link", "in-an-image-in-the-alt-text"])
def test_a_code_span_of_two_backticks_in_the_alt_text_of_an_image_holds_no_path(capsys, tmp_path, text):
    """#2245: a code span of any backtick run is code, also in the alt text of an image (parsed as a string of its own)."""
    span = "`` `docs/missing.md` ``"
    assert masked(text + "\n") == text.replace(span, ("(<" * len(span))[:len(span)]) + "\n"  # blanked in its own place
    assert split(text + "\n").spans == []
    claims, code = _scan(capsys, tmp_path, text + "\n")
    assert {c[3] for c in claims} == {"ok"} and all(c[1] == "link" for c in claims)
    assert code == 0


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


@pytest.mark.parametrize("text", [
    "<div>\n- **docs/missing.md**\n</div>",
    "<!--\n- **docs/missing.md**\n-->",
    "- **docs/<name>/missing.md**: one per task.",
], ids=["html-block", "comment-block", "tag-in-the-name"])
def test_a_bold_name_in_raw_html_is_no_path_claim(capsys, tmp_path, text):
    """#2246: the bold name at the head of a list item is read where a code span is, so not in an HTML block or a tag."""
    claims, code = _scan(capsys, tmp_path, text + KEPT)
    assert claims == _kept(text.count("\n") + 3)
    assert code == 0


def test_a_list_item_line_of_an_html_block_opens_no_fence(capsys, tmp_path):
    """#2246: the block ends at the blank line, and the indented line after it is prose, so its link is read."""
    claims, code = _scan(capsys, tmp_path, "<div>\n- ```\n\n  See [x](docs/missing.md).\n")
    assert claims == [(4, "link", "docs/missing.md", "fail")]
    assert code == 1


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


_DESTINATIONS = {"https": "https{colon}//docs.acme.dev/a", "http": "http{colon}//docs.acme.dev/a", "mailto": "mailto{colon}dev@acme.dev"}
_COLONS = {"backslash": "\\:", "decimal": "&#58;", "hex": "&#x3A;", "named": "&colon;"}


@pytest.mark.parametrize("form", ["{}", "<{}>"], ids=["plain", "angle-brackets"])
@pytest.mark.parametrize("colon", list(_COLONS), ids=list(_COLONS))
@pytest.mark.parametrize("scheme", list(_DESTINATIONS), ids=list(_DESTINATIONS))
def test_an_escaped_or_entity_encoded_scheme_is_another_site_and_gets_no_claim(capsys, tmp_path, scheme, colon, form):
    """#2278: CommonMark decodes the escape or the character reference of a destination, so `https\\://x` is `https://x`."""
    target = form.format(_DESTINATIONS[scheme].format(colon=_COLONS[colon]))
    claims, code = _scan(capsys, tmp_path, f"- [a]({target})" + KEPT)
    assert claims == _kept(3)
    assert code == 0


def test_a_percent_encoded_scheme_stays_a_path_and_an_escaped_path_resolves(capsys, tmp_path):
    """#2278: `%3A` is no Markdown escape, so `https%3A//x` is a relative path; an escape in a relative path is decoded too."""
    agents = "- [a](https%3A//docs.acme.dev/pct)\n- [b](docs/guide\\.md) and [c](docs&#47;guide.md)\n- [d](https://docs.acme.dev/plain)\n"
    claims, code = _scan(capsys, tmp_path, agents)
    assert claims == [(1, "link", "https%3A//docs.acme.dev/pct", "fail"),
                      (2, "link", "docs/guide\\.md", "ok"), (2, "link", "docs&#47;guide.md", "ok")]
    assert code == 1


@pytest.mark.parametrize("colon", list(_COLONS), ids=list(_COLONS))
def test_the_skill_checks_decode_a_destination_with_the_same_decoder(colon):
    """#2278: a code span that is the label of an inline link to a URL is not checked (docs/external-content.md), also
    when the scheme of that URL is escaped: the skill checks read the destination with the decoder of `repo scan`."""
    line = f"[`examples/a.py`](https{_COLONS[colon]}//docs.acme.dev/a.py) and `scripts/b.py`"
    assert link_pieces([line])[1] == ["scripts/b.py"]


@pytest.mark.parametrize("reference, other", [
    ("&#1;", "gude.md"), ("&#x1F;", "gude.md"), ("&#xFFFF;", "gude.md"), ("&#128;", "gu\u20acde.md"),
], ids=["control", "hex-control", "noncharacter", "windows-1252"])
def test_a_numeric_reference_to_no_character_names_no_other_file(capsys, tmp_path, reference, other):
    """#2278: such a number is U+FFFD (docs/repo-evaluation-contract.md), so the link does not reach ``other``, the file
    that dropping it, or reading it as Windows-1252, would name."""
    claims, code = _scan(capsys, tmp_path, f"[x](docs/gu{reference}de.md)\n", files=(f"docs/{other}",))
    assert claims == [(1, "link", f"docs/gu{reference}de.md", "fail")]
    assert code == 1


@pytest.mark.parametrize("written, read", [
    ("a\\&amp;b", "a&amp;b"),  # one pass: an escaped `&` starts no reference
    ("&#0;&#8;&#11;&#14;&#127;&#159;&#xD800;&#xFDD0;&#x110000;", "\ufffd" * 9),  # no character, as markdown-it reads it
    ("&#9;&#10;&#12;&#13;&#32;&#160;&#x10FFFD;", "\t\n\x0c\r \xa0\U0010fffd"),
    ("a&amp;b&#x41;&#66;", "a&bAB"),
    ("a&nosuch;b&notit;c&notit", "a&nosuch;b&notit;c&notit"),  # an unknown name, also one a legacy name starts, stays
    ("a\\b\\_c", "a\\b_c"),  # only ASCII punctuation is escaped
], ids=["escaped-reference", "no-character", "kept-numbers", "references", "unknown-names", "letter-after-backslash"])
def test_the_decoder_reads_escapes_and_references_as_commonmark_does(written, read):
    """#2278: the one decoder of `repo scan`, `--online` and the skill checks (CommonMark: backslash escapes, entity and
    numeric character references)."""
    assert decoded(written) == read


def test_the_shown_text_blanks_every_line_of_a_reference_definition():
    """A reader sees no link reference definition, so the words of a dependency are not read in it (#2089)."""
    text = '[a]: g.md\n"requires"\n\nSee [a].\n'
    assert [line.strip() for line in shown(text).split("\n")] == ["", "", "", "See [a].", ""]
