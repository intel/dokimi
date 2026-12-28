# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The link and path checks of `skill check` and `catalog check` read no link and no path in text CommonMark does not
read as one: indented code, an autolink, a tag, a comment (#2323), an HTML block (#2290).

docs/external-content.md: "Text that CommonMark shows as code or raw HTML holds no link and no path for these checks".
The expected links are those of markdown-it-py (`markdown_links.reference_links`), not written by hand.
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.external import finding_lines, read_skill_manifest, review_skills
from dokimi.external.skill_markdown import labelled_paragraphs, link_pieces, link_view
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.markdown_links import HTML_BLOCKS, LINKS, NOT_LINKS, as_href, reference_links

FRONT = "---\nname: demo\ndescription: Use when testing a demo.\n---\n"
LINK_CODES = ("link-missing", "link-escapes-skill", "path-missing", "path-escapes-skill")


def _lines(text: str) -> list[str]:
    return [line for _, line in link_view(text)]


def _links(text: str) -> list[str]:
    return sorted(link_pieces(_lines(text))[0])


def _write(root: Path, body: str) -> None:
    skill = root / "skills" / "demo"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_bytes((FRONT + body).encode("utf-8", errors="strict"))


def _catalog_check(root: Path, body: str, capsys: pytest.CaptureFixture[str]) -> list[tuple[str, str, int]]:
    """Every finding `dokimi catalog check --format json` prints for a skill with this body: code, target, line."""
    _write(root, body)
    args = build_parser().parse_args(["catalog", "check", "--root", str(root), "--kind", "skills", "--format", "json"])
    args.func(args)
    [row] = json.loads(capsys.readouterr().out)["skills"]
    return [(f["code"], f["message"].split("'")[1], f["line"]) for f in row["findings"]]


def _found(root: Path, body: str) -> list[tuple[str, str, int | None]]:
    """The link and path findings of a skill with this body: code, the quoted target, line."""
    _write(root, body)
    [review] = review_skills(read_skill_manifest(root))
    return [(f.code, f.message.split("'")[1], f.line) for f in review.findings if f.code in LINK_CODES]


@pytest.mark.parametrize("name", sorted(NOT_LINKS))
def test_text_commonmark_reads_as_no_link_gives_no_link(name: str) -> None:
    """#2323: the destination is not read, though the text spells a link."""
    text = NOT_LINKS[name].format("references/x.md")
    assert reference_links(text) == [], "the document does not test what it says"
    assert _links(text) == []


@pytest.mark.parametrize("name", sorted(HTML_BLOCKS))
def test_a_line_of_an_html_block_gives_no_link_and_no_finding(tmp_path: Path, name: str) -> None:
    """#2290: CommonMark writes the lines of an HTML block of any start condition as they are, so none holds a link; the
    link after the block is found on its own line."""
    text = HTML_BLOCKS[name].format("missing.md")
    assert reference_links(text) == [], "the document does not test what it says"
    assert _links(text) == []
    body = text + "\nSee [real](missing.md).\n"
    assert _found(tmp_path, body) == [("link-missing", "missing.md", (FRONT + body).count("\n"))]


@pytest.mark.parametrize("name", sorted(HTML_BLOCKS))
def test_a_line_of_an_html_block_gives_no_label(name: str) -> None:
    """#2290: a link to a URL there has no label either."""
    labels = labelled_paragraphs(_lines(HTML_BLOCKS[name].format("https://docs.invalid/x")))
    assert [spans for _, _, spans in labels if spans] == []


def test_a_code_span_in_an_html_block_names_no_file(tmp_path: Path) -> None:
    """#2290: backticks right under `<div>` are text of the block, so the path between them is not checked; after the
    blank line that ends the block they are a code span."""
    assert _found(tmp_path, "<div>\nRun `scripts/a.py`\n</div>\n") == []
    assert _found(tmp_path, "<div>\n\nRun `scripts/a.py`\n\n</div>\n") == [("path-missing", "scripts/a.py", 7)]


@pytest.mark.parametrize("name", sorted(LINKS))
def test_a_link_beside_such_text_is_still_read(name: str) -> None:
    """#2323: the same link in a paragraph, an item, a quote, a table cell or a heading, next to or around a tag."""
    text = LINKS[name].format("references/x.md")
    assert reference_links(text) == ["references/x.md"], "the document does not test what it says"
    assert _links(text) == ["references/x.md"]


@pytest.mark.parametrize("text", [
    "[a]<b> x.md>)\n", "[a]<b>(x.md)\n", "[a]<https://e.invalid> x.md>)\n", "[a](x.md <br>)\n", "[a](<b><c>)\n",
    "[a](<b> y>)\n", "[a](<b> y.md)\n", "[a](x.md <a\nb='c'>)\n", "[k]: <b> x\n", "[k]: <b c>d\n", "[k]: <b><c>\n",
    "[k]: x.md <b>\n", "[k]:\n<b c='d'>e\n", "[k]<b>: x.md\n", "<b>[k]: x.md\n",
])
def test_a_blanked_tag_makes_no_link_of_the_text_around_it(text: str) -> None:
    """#2323: a tag or an autolink right after `]`, inside the parentheses or in a definition's place leaves text that
    is no link, so the characters it is blanked with must not complete one."""
    assert reference_links(text) == [], "the document does not test what it says"
    assert _links(text) == []


@pytest.mark.parametrize("parts", [
    ("[", "a", "]", "(", "x.md", ")"), ("[", "a", "]", "(", " ", "x.md", " ", '"t"', ")"),
    ("[", "a", "]", "(", "<", "x.md", ">", ")"), ("![", "a", "]", "(", "x.md", ")"),
], ids=["inline", "title", "angle", "image"])
def test_a_tag_or_autolink_at_each_place_of_a_link_reads_as_markdown_it_reads_it(parts: tuple[str, ...]) -> None:
    """#2323: before, between and after every part of an inline link, bare, with a blank before and with one after."""
    for put in ("<b>", "</b>", "<https://e.invalid/a>", "<!-- c -->", '<a t="](z.md)">'):
        for at in range(len(parts) + 1):
            for piece in (put, " " + put, put + " "):
                text = "".join((*parts[:at], piece, *parts[at:])) + "\n"
                assert sorted(map(as_href, _links(text))) == reference_links(text), text


@pytest.mark.parametrize("name", sorted(NOT_LINKS))
def test_text_commonmark_reads_as_no_link_gives_no_label(name: str) -> None:
    """#2323: the label of a link to a URL is not checked for paths; text that is no link has no such label."""
    labels = labelled_paragraphs(_lines(NOT_LINKS[name].format("https://docs.invalid/x")))
    assert [spans for _, _, spans in labels if spans] == []


def test_a_definition_under_a_comment_line_is_read() -> None:
    """#2323: the lines of a comment block are blank, so they are no paragraph the definition would continue."""
    assert _links("<!-- x -->\n[g]: a.md\n") == ["a.md"]


def test_a_fence_under_a_blanked_list_marker_is_still_a_fence() -> None:
    """#2323: `10. <div>` is blanked with its marker; the fence four columns in belongs to the item, not to indented code."""
    text = "10. <div>\n\n    ```\n    [a](b.md)\n    ```\n\n    [c](d.md)\n"
    assert reference_links(text) == ["d.md"]
    assert link_pieces(_lines(text)) == (["d.md"], [])


@pytest.mark.parametrize(("text", "spans"), [
    ("Run ``scripts/a.py`` now.\n", ["scripts/a.py"]),
    ("Run ``[x](b.md)`` now.\n", ["[x](b.md)"]),
    ("Run `<b t=\"[x](b.md)\">` now.\n", ['<b t="[x](b.md)">']),
    ("Run `scripts/a.py\n--all` now.\n", ["scripts/a.py --all"]),
    ("Text.\n\n    `scripts/a.py`\n", []),
    ("See <a title='`scripts/a.py`'>x</a> and <!-- `scripts/b.py` -->.\n", []),
])
def test_code_spans_are_given_whole_and_none_from_code_or_html(text: str, spans: list[str]) -> None:
    """#2323: a span of any number of backticks is the second value of `link_pieces`; one in raw HTML is no span."""
    assert link_pieces(_lines(text)) == ([], spans)


@pytest.mark.parametrize("before", ["", "one\r\ntwo\r\n\r\n", "one\x0ctwo\n\n", "one\u2028two\n\n"],
                         ids=["start", "crlf", "form-feed", "line-separator"])
@pytest.mark.parametrize("name", sorted(set(NOT_LINKS) - {"two-backtick-span"}))
def test_a_finding_is_on_the_line_of_the_link_and_not_of_its_copy_in_code_or_html(
        tmp_path: Path, name: str, before: str) -> None:
    """#2323: the same destination in the construct above gives neither a finding nor the line of the link's finding."""
    body = before + NOT_LINKS[name].format("missing.md") + "\nSee [real](missing.md).\n"
    line = FRONT.count("\n") + body.count("\n")
    assert _found(tmp_path, body) == [("link-missing", "missing.md", line)]


def test_a_text_copy_in_code_or_html_does_not_take_the_line_of_a_span(tmp_path: Path) -> None:
    """#2323: `path-escapes-skill` is on the line of the span, not of the comment or indented code that names the file."""
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "x.md").write_text("x\n", encoding="utf-8")
    body = "<!-- `../../shared/x.md` -->\n\nText.\n\n    `../../shared/x.md`\n\nRead `../../shared/x.md`.\n"
    assert _found(tmp_path, body) == [("path-escapes-skill", "../../shared/x.md", 11)]


def test_a_path_a_comment_links_and_prose_names_is_a_missing_path(tmp_path: Path) -> None:
    """#2323: a link in a comment is no link, so it no longer stands for the finding of the span that names the file."""
    assert _found(tmp_path, "<!-- [a](references/a.md) -->\n\nRead `references/a.md`.\n") == [
        ("path-missing", "references/a.md", 7)]


def test_a_span_in_a_comment_does_not_take_the_line_of_a_missing_path(tmp_path: Path) -> None:
    """#2323: `path-missing` is on the line of the span the check reads, not of the comment with the same path."""
    body = "See <!-- `scripts/a.py` --> below.\n\nRun `scripts/a.py`.\n"
    assert _found(tmp_path, body) == [("path-missing", "scripts/a.py", 7)]


def test_catalog_check_reports_only_the_link_of_the_issue_that_commonmark_reads(tmp_path: Path, capsys) -> None:
    """#2323: the issue's body, one construct per paragraph, and a link after them."""
    body = ("    [i](references/indented.md)\n\n<https://example.invalid/[a](references/autolink.md)>\n\n"
            '<a title="[t](references/attr.md)">x</a>\n\n<!-- [c](references/comment.md) -->\n\n'
            "See [r](references/real.md).\n")
    assert _catalog_check(tmp_path, "# Demo\n\n" + body, capsys) == [("link-missing", "references/real.md", 15)]


def test_catalog_check_reports_no_link_of_the_html_block_of_the_issue(tmp_path: Path, capsys) -> None:
    """#2290: the issue's body is a skill with no finding."""
    assert _catalog_check(tmp_path, "# Demo\n\n<div>\n[guide](references/missing.md)\n</div>\n", capsys) == []


@pytest.mark.parametrize("text", [
    "<details>\n<summary>Files</summary>\n[scripts](scripts/)\n</details>\n", "See <!-- [scripts](scripts/) --> here.\n",
], ids=["details", "comment"])
def test_a_folder_link_in_raw_html_still_names_its_files(tmp_path: Path, text: str) -> None:
    """#2323: `bundle-file-unreferenced` asks whether any text names a file (docs/external-content.md), so a folder link
    in raw HTML still covers the files under it."""
    scripts = tmp_path / "skills" / "demo" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "a.py").write_text("x = 1\n", encoding="utf-8")
    _write(tmp_path, text)
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert [f.code for f in review.findings] == []


def test_the_view_is_built_once_for_all_findings_of_a_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2323: each finding looks up its line, and the inline parse of the view is dearer than the block parse was."""
    calls: list[str] = []

    def counted(body: str) -> list[tuple[int, str]]:
        calls.append(body)
        return link_view(body)

    monkeypatch.setattr(finding_lines, "link_view", counted)
    body = "".join(f"See [x](missing-{k}.md) and `scripts/m{k}.py`.\n\n" for k in range(40))
    assert len(_found(tmp_path, body)) == 80
    assert len(calls) == 1


def test_a_blank_line_the_view_adds_has_no_line_of_the_file() -> None:
    """#2323: the line of the blank put where a quote starts is 0, which no finding takes."""
    assert finding_lines.body_view("a\n> b\n") == [(1, "a"), (0, ""), (2, "b")]


def test_a_change_to_one_view_does_not_reach_the_next() -> None:
    """#2323: the check blanks the lines of its own list, so a kept view must not be that list."""
    text = "See [a](b.md).\n"
    finding_lines.body_view(text).clear()
    assert finding_lines.body_view(text) == [(1, "See [a](b.md).")]


@pytest.mark.parametrize("piece", ["[](", "<a ", "x <!-- ", "x <b>y</b> <https://e.invalid/a> ", "---\n[x\n"],
                         ids=["openers", "open-tags", "open-comments", "tags", "rules"])
def test_a_hostile_body_is_viewed_in_linear_time(piece: str) -> None:
    """#2323: the inline parse of the view adds no growth order (`[](` and `---` are the shapes of the older tests)."""
    ratio, _ = growth(lambda k: partial(link_view, piece * k), 50)
    assert ratio < GROWTH_LIMIT
