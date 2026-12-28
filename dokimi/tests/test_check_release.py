# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for scripts/check_release.py — the release-readiness check."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_release.py"
_spec = importlib.util.spec_from_file_location("check_release", _SCRIPT)
assert _spec and _spec.loader
cr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cr)

CHANGELOG = """# Changelog

## [Unreleased]

<!-- scriv-insert-here -->

<a id='changelog-0.2.0'></a>
## [0.2.0] — 2026-11-01

### Added

- **New thing** — it does more.

<a id='changelog-0.1.0'></a>
## [0.1.0] — 2026-10-15

### Added

- **First** — release.
"""


def _project(tmp_path: Path, version="0.2.0", changelog=CHANGELOG, fragments=()) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "dokimi"\nversion = "{version}"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "README.md").write_text("how to", encoding="utf-8")
    # Not fragments: scriv reads *.md only.
    (tmp_path / "changelog.d" / ".gitkeep").write_text("", encoding="utf-8")
    (tmp_path / "changelog.d" / "fragment_template.md.j2").write_text("t", encoding="utf-8")
    for name in fragments:
        (tmp_path / "changelog.d" / name).write_text("### Fixed\n\n- x\n", encoding="utf-8")
    return tmp_path


def test_release_notes_are_one_section():
    notes = cr.release_notes(CHANGELOG, "0.2.0")
    assert notes == "### Added\n\n- **New thing** — it does more."
    assert cr.release_notes(CHANGELOG, "0.1.0").endswith("- **First** — release.")
    assert cr.release_notes(CHANGELOG, "0.3.0") is None
    assert cr.release_notes(CHANGELOG, "0.1") is None    # no prefix match on 0.1.0
    assert cr.release_notes("## [0a2b0]\n\n- x\n", "0.2.0") is None  # the dots are literal


def test_a_heading_must_start_its_line():
    text = "## [Unreleased]\n\n- see ## [0.3.0] below\n\n### [0.3.0]\n\n- x\n"
    assert cr.release_notes(text, "0.3.0") is None


def test_a_ready_tree_passes(tmp_path):
    found, notes = cr.problems("v0.2.0", _project(tmp_path))
    assert found == []
    assert notes and "New thing" in notes


def test_tag_must_match_the_version(tmp_path):
    found, _ = cr.problems("v0.2.1", _project(tmp_path))
    assert any("does not match project.version '0.2.0'" in p for p in found)
    found, _ = cr.problems("0.2.0", _project(tmp_path / "b"))   # missing the v
    assert found
    found, _ = cr.problems("v0.2.0.1", _project(tmp_path / "c"))  # the tag only starts with it
    assert found


def test_a_section_with_only_a_category_heading_has_no_entries(tmp_path):
    changelog = "# Changelog\n\n## [0.2.0] — 2026-11-01\n\n### Added\n\n<!-- - x -->\n"
    found, notes = cr.problems("v0.2.0", _project(tmp_path, changelog=changelog))
    assert notes == "### Added\n\n<!-- - x -->"
    assert any("no entries under '## [0.2.0]'" in p for p in found)


def _section(body: str) -> str:
    return f"# Changelog\n\n## [0.2.0] — 2026-11-01\n\n{body}\n\n## [0.1.0] — 2026-10-15\n\n- **First** — x.\n"


@pytest.mark.parametrize("body", [
    "### Fixed\n\n<!--\n- **Draft entry**\n-->",
    "### Fixed\n\n<!--\n- **Draft entry**",               # comment never closed
    "### Fixed\n\n<!-- a -->\n<!-- b\n- x\n-->",
    "### Fixed\n\n```markdown\n- **Example**\n```",         # a bullet in an example is no entry
    "### Fixed\n\n~~~\n- **Example**\n~~~",
])
def test_commented_or_fenced_bullets_are_not_entries(tmp_path, body):
    """#1290: a bullet inside a comment or a fence is not an entry."""
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=_section(body)))
    assert any("no entries under '## [0.2.0]'" in p for p in found)


def test_a_bullet_after_a_comment_or_fence_is_an_entry(tmp_path):
    body = "<!--\n- x\n-->\n```\n- y\n```\n- **Real** — z."
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=_section(body)))
    assert found == []


def test_a_heading_inside_a_fence_does_not_end_the_section():
    """#1290: --notes copies the whole section, fenced example included."""
    body = ("- **Example** — copy.\n\n```markdown\n## Example heading\n<a id='x'></a>\n```\n\n"
            "- **Follow-up** — mine.")
    assert cr.release_notes(_section(body), "0.2.0") == body
    longer = "````\n```\n## [0.1.0]\n````\n- tail"   # a shorter fence does not close a longer one
    assert cr.release_notes(_section(longer), "0.2.0") == longer
    tilde = "~~~\n## h\n~~~\n- tail"
    assert cr.release_notes(_section(tilde), "0.2.0") == tilde


def test_a_version_heading_inside_a_fence_is_not_a_section():
    """#1290: a fenced example of a version heading is not a release section."""
    text = "# Changelog\n\n```\n## [0.3.0]\n- x\n```\n"
    assert cr.release_notes(text, "0.3.0") is None
    assert cr.release_notes("", "0.3.0") is None


def test_a_version_heading_inside_a_comment_is_not_a_section(tmp_path):
    """#1290: a commented-out section is not a release section."""
    text = "# Changelog\n\n<!--\n## [0.2.0]\n- Hidden entry\n-->\n"
    assert cr.release_notes(text, "0.2.0") is None
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert any("no entries under '## [0.2.0]'" in p for p in found)


def test_a_fence_marker_inside_a_comment_opens_no_fence():
    """#1290: backticks in a comment do not hide the heading in the real fence."""
    body = "- Real entry\n\n<!--\n```\n-->\n\n```\n## Example heading\n```\n\n- Later entry"
    assert cr.release_notes(_section(body), "0.2.0") == body
    inline = "<!-- a --> ```\n- x\n<!-- b -->\n- y"   # text after a comment on a fence-like line
    assert cr.release_notes(_section(inline), "0.2.0") == inline


def test_inline_code_does_not_open_a_comment():
    """#1290: a `<!--` in an inline code span does not hide the next section boundary."""
    text = "## [0.2.0]\n\n- Document `<!--` syntax.\n\n## [0.1.0]\n\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "- Document `<!--` syntax."
    assert cr._has_entry("- `<!--`")


def test_a_code_span_with_backticks_does_not_open_a_comment():
    """#1290: a longer delimiter lets a span hold backticks and a `<!--`."""
    text = "## [0.2.0]\n\n- Write ``a ` <!-- b`` here.\n\n## [0.1.0]\n\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "- Write ``a ` <!-- b`` here."
    assert cr._has_entry("A lone ` then <!-- open\n- shown\n-->")   # a bullet ends the paragraph: the comment never closes


def test_a_multiline_code_span_does_not_open_a_comment():
    """#1290: a span may run over lines; a `<!--` inside it opens nothing."""
    text = ("## [0.2.0]\n\n- Document `first\nsecond <!-- third` marker.\n\n"
            "## [0.1.0]\n\n- Old entry.\n")
    assert cr.release_notes(text, "0.2.0") == "- Document `first\nsecond <!-- third` marker."


def test_backticks_in_a_comment_do_not_hide_its_end():
    """#1290: backticks inside a comment are literal, so they cannot shield `-->`."""
    assert cr._has_entry("<!-- ` --> `\n\n- Real entry.")


def test_an_escaped_comment_opener_opens_nothing():
    """#1290: ``\\<!--`` renders as text, so the bullet after it is visible."""
    assert cr._has_entry("Write \\<!-- literally.\n\n- Real entry.")


@pytest.mark.parametrize("html", ['<a title="<!--">\nx</a>', "<style>\n/* <!-- */\n</style>"])
def test_an_opener_inside_a_tag_or_a_raw_text_element_opens_nothing(html):
    """#2303: such a ``<!--`` opens no comment in the changelog either."""
    assert cr._has_entry(f"{html}\n\n- Real entry.")


_HELD_BY_HTML = {
    "attribute-open": '<div title="<!--">\nx\n</div>',
    "attribute-closed": '<div title="<!-- a -->">\nx\n</div>',
    "script-open": '<script>\nvar s = "<!--";\n</script>',
    "script-closed": '<SCRIPT>\nvar s = "<!-- a -->";\n</SCRIPT>',
    "style": "<style>\n/* <!-- a --> */\n</style>",
    "textarea": "<textarea><!-- a --></textarea>",
    "title": "<title><!--</title>\nx",
    "script-never-closed": "<script>\n<!-- a -->",
    "paragraph": 'See <a title="<!-- a -->">x</a> here.',
    "paragraph-element": "See <textarea><!-- a --></textarea> here.",
    "heading": '### <a title="<!-- a -->">x</a>',
    "list-item": '- <div title="<!--">\n  x\n  </div>',
    "quoted-tag-over-lines": '> <div\n> title="<!--">\n> x\n> </div>',
    "quoted-in-a-list": '- > <div\n  > title="<!-- a -->">\n  > x',
    "backtick-in-raw-html": '<p>`</p><a title="`<!-- a -->">\nx',
}


@pytest.mark.parametrize("text", _HELD_BY_HTML.values(), ids=_HELD_BY_HTML)
def test_comment_removal_keeps_what_a_tag_or_a_raw_text_element_holds(text):
    """#2303: such a ``<!--`` opens no comment, so nothing of the text goes."""
    assert cr.uncommented(text) == text


@pytest.mark.parametrize("text, left", [
    ('<div title="<!--"> <!-- open\nx', '<div title="<!--"> \n'),
    ('<!-- c --> <a title="<!-- a -->">\nx', ' <a title="<!-- a -->">\nx'),
    ("<div>\n`<!-- a -->`\n</div>", "<div>\n``\n</div>"),
    ("Use the <style> tag <!-- note --> here.", "Use the <style> tag  here."),
], ids=["opener-after-a-tag", "comment-block", "backticks-in-raw-html", "element-named-in-prose"])
def test_comment_removal_beside_a_tag_still_removes_the_comment(text, left):
    """#2303: a real comment beside a tag is one."""
    assert cr.uncommented(text) == left


#: Markdown text that is no CommonMark raw HTML: it shows as written, so a comment in it is one.
_NO_MARKDOWN_TAG = {
    "bang-in-name": "<a! t=C>",
    "underscore-in-name": "<b_c t=C>",
    "dot-in-name": "<a.b t=C>",
    "colon-in-name": "<a:b t=C>",
    "bang-attribute": "<a !=C>",
    "digit-attribute": "<a 1=C>",
    "no-space-between-attributes": '<a t="1"u=C>',
    "slash-before-attribute": "<a/t=C>",
    "control-character-in-value": "<a t=\x01 u=C>",
    "end-tag-with-attribute": "</a t=C>",
    "element-with-a-bad-attribute": "<textarea !>C</textarea>",
    "element-never-closed": "<textarea>C",
}


@pytest.mark.parametrize("shape", _NO_MARKDOWN_TAG.values(), ids=_NO_MARKDOWN_TAG)
def test_a_comment_in_text_that_is_no_commonmark_tag_is_removed(shape):
    """#2303: CommonMark's grammar decides what a tag is in Markdown text."""
    text = f"See {shape} here."
    assert cr.uncommented(text.replace("C", '"<!-- x -->"')) == text.replace("C", '""')


@pytest.mark.parametrize("text", [
    '<a-1 :b._-c="<!-- x -->" d = \'<!-- x -->\' e=f />',
    '<a\nt="<!-- x -->">',
    "<?pi <!-- x --> ?>",
    "<!DOCTYPE <!-- x -->",
    "<![CDATA[<!-- x -->]]>",
    '<textarea title="</textarea>"><!-- x --></textarea>',
    "<TITLE a='</title>'><!-- x --></title >",
], ids=["names-and-values", "over-a-line-end", "processing", "declaration", "cdata", "close-in-attribute",
        "close-in-attribute-any-case"])
def test_comment_removal_keeps_what_commonmark_raw_html_holds(text):
    """#2303: in Markdown text too."""
    assert cr.uncommented(f"See {text} here.") == f"See {text} here."


#: A line of a raw HTML block, which a browser reads: none of these ``<!--`` opens a comment there.
_HELD_BY_A_BROWSER = {
    "bang-in-name": '<a! t="<!-- x -->">',
    "no-space-between-attributes": '<a t="1"u="<!-- x -->">',
    "slash-before-attribute": '<a/t="<!-- x -->">',
    "quote-in-name": '<a b"c t="<!-- x -->">',
    "quote-starts-name": '<a "b" t="<!-- x -->">',
    "equals-in-tag-name": '<a= t="<!-- x -->">',
    "blanks-around-equals": '<a t =\n "<!-- x -->">',
    "greater-than-in-value": '<a t="1>2" u="<!-- x -->">',
    "single-quoted-value": "<a t='<!-- x -->'>",
    "quote-in-value": '<a b=c"d t="<!-- x -->">',
    "end-tag-with-attribute": '</a t="<!-- x -->">',
    "processing": "<?pi <!-- x -->",
    "declaration": "<!DOCTYPE <!-- x -->",
    "cdata": "<![CDATA[ <!-- x -->",
    "end-tag-with-no-name": "</ <!-- x -->",
    "close-in-attribute": '<textarea title="</textarea>"><!-- x --></textarea>',
    "close-in-attribute-never-closed": '<textarea title="</textarea>"><!-- x',
    "close-in-attribute-without-space": '<style a="1"b="</style>"><!-- x --></style>',
    "close-in-end-tag": '<script></script t="<!-- x -->">',
    "longer-end-tag": "<script></scripts><!-- x --></script>",
}


@pytest.mark.parametrize("html", _HELD_BY_A_BROWSER.values(), ids=_HELD_BY_A_BROWSER)
def test_comment_removal_keeps_what_a_browser_reads_in_a_tag_of_raw_html(html):
    """#2303: a raw HTML block is the browser's to read."""
    assert cr.uncommented(f"<div>\n{html}") == f"<div>\n{html}"


@pytest.mark.parametrize("html", [
    "<script></script x>",
    "<script></SCRIPT/>",
    "<scripts>",
    "<\u017fcript>",
    '<a t="y>',
    "<a t='y>",
    "<a ",
], ids=["end-tag-with-junk", "self-closing-end-tag", "longer-name", "long-s-is-no-s", "open-double-quote",
        "open-single-quote", "less-than-ends-the-reading"])
def test_a_comment_past_the_end_of_a_tag_of_raw_html_is_removed(html):
    """#2303: the tag or the element ended, or there was none."""
    assert cr.uncommented(f"<div>\n{html}<!-- x -->") == f"<div>\n{html}"


@pytest.mark.parametrize("text, left", [
    ("<div>\n<!-- open\n\n<div>--> Visible text\n\nthen --> this", "<div>\n\n\n Visible text\n\nthen --> this"),
    ("<div>\n<!-- open\n\n<!-- b --> a <!-- c --> d", "<div>\n\n\n a  d"),
    ("<div>\n<!-- open\n\n<div>--> a <!-- b\n\nhidden\n\n--> c", "<div>\n\n\n a \n\n\n\n c"),
    ('<div>\n<!-- open\n\n> --> <div\n> title="<!-- a -->">', '<div>\n\n\n <div\n> title="<!-- a -->">'),
    ("<div>\n<!-- open\n\n```\n--> code\n```\n\n--> shown", "<div>\n\n\n\n\n\n\n shown"),
    ("<div>\n<!-- open\n\nhidden", "<div>\n\n\n"),
], ids=["text-after-the-close", "comment-after-the-close", "opened-again", "quoted-tag-after-the-close",
        "close-in-code", "never-closed"])
def test_comment_removal_keeps_what_follows_the_close_of_a_comment_left_open(text, left):
    """#2303: the comment ends at the ``-->``, not at the end of its line."""
    assert cr.uncommented(text) == left


def test_a_comment_opened_on_the_heading_hides_nothing(tmp_path):
    """A heading is one line: CommonMark reads ``<!--`` on it as text, so the bullet after it is an entry."""
    text = "## [0.2.0] <!-- draft\n- Real entry\n-->\n\n## [0.1.0]\n- Old entry\n"
    assert cr._section_has_entry(text, "0.2.0")
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


@pytest.mark.parametrize("empty", ["<!-->", "<!--->"])
def test_an_empty_html_comment_does_not_open_a_comment(tmp_path, empty):
    """#1290: ``<!-->`` and ``<!--->`` are complete comments, so the next line stays visible."""
    text = f"## [0.2.0]\n{empty}\n- Real entry\n\n## [0.1.0]\n- Old entry\n"
    assert cr._section_has_entry(text, "0.2.0")
    assert cr.release_notes(text, "0.2.0") == f"{empty}\n- Real entry"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_code_span_does_not_cross_a_heading_or_comment_block(tmp_path):
    """#1290: a tick on the heading cannot pair with one inside the next comment."""
    text = "## [0.2.0] `\n<!-- `\n- Hidden entry\n-->\n"
    assert not cr._section_has_entry(text, "0.2.0")
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert any("no entries under '## [0.2.0]'" in p for p in found)
    assert cr._has_entry("A `tick\n## Heading `\n- Real entry")


def test_a_code_span_does_not_cross_a_list_item(tmp_path):
    """#1290: a list item interrupts a paragraph, so two lone ticks pair with nothing."""
    text = "## [0.2.0]\n\nExample `literal\n- Real entry with ` marker\n"
    assert cr._section_has_entry(text, "0.2.0")
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_an_indented_code_example_is_not_a_fence(tmp_path):
    """#1290: four spaces make code, not a fence, and notes keep the first line's indent."""
    text = "## [0.2.0]\n\n    ```\n\n- Real entry.\n"
    assert cr.release_notes(text, "0.2.0") == "    ```\n\n- Real entry."
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_an_ordered_item_ends_the_paragraph_a_code_span_lives_in(tmp_path):
    """#1290: ``1.`` interrupts a paragraph, so its comment is not closed by an earlier backtick."""
    text = "## [0.2.0]\n\nExample `literal\n1. <!-- draft `\n   - Hidden entry\n   -->\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert any("no entries" in problem for problem in found)


def test_a_fence_opened_on_a_list_item_line_is_tracked():
    """#1290: ``- ```md`` opens a fence, so its closer is not read as a new opener."""
    text = "## [0.2.0]\n\n- ```markdown\n  example\n  ```\n\n- Real entry.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "- ```markdown\n  example\n  ```\n\n- Real entry."


def test_a_comment_marker_in_indented_code_is_literal(tmp_path):
    """#1290: an indented code line opens no comment, so the entry after it counts."""
    text = "## [0.2.0]\n\n    <!-- literal example\n\n- Real entry.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "    <!-- literal example\n\n- Real entry."
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_indented_code_right_after_a_heading_is_literal(tmp_path):
    """#1290: indented code needs no blank line after a heading, but it cannot interrupt a paragraph."""
    text = "## [0.2.0]\n    <!-- literal example\n\n- Real entry.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "    <!-- literal example\n\n- Real entry."
    assert cr._section_has_entry(text, "0.2.0")
    text = "## [0.2.0]\nText\n    <!-- comment\n\n- Real.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr._section_has_entry(text, "0.2.0")   # a paragraph line: its comment never closes


def test_an_indented_comment_line_keeps_the_paragraph_open():
    """``    <!-- closed -->`` continues the paragraph, so the next indented opener is text that closes nowhere."""
    text = ("## [0.2.0]\nText\n    <!-- closed -->\n    <!-- comment\n\n- Real.\n-->\n\n"
            "## [0.1.0]\n- Old.\n")
    assert cr._section_has_entry(text, "0.2.0")


def test_an_indented_nested_bullet_still_counts(tmp_path):
    text = "## [0.2.0]\n\n1. Top.\n\n    - Nested entry.\n"
    assert cr._section_has_entry(text, "0.2.0")


def test_a_fence_on_a_multi_digit_item_closes_at_its_content_indent(tmp_path):
    text = "## [0.2.0]\n\n10. ```markdown\n    example\n    ```\n\n- Real entry.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == text.split("\n## [0.1.0]")[0][len("## [0.2.0]\n\n"):].rstrip()
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_fence_in_a_list_item_ends_with_the_item(tmp_path):
    text = "## [0.2.0]\n\n- ~~~markdown\n  example\n\n- Real entry.\n\n## [0.1.0]\n- Old entry.\n"
    assert cr.release_notes(text, "0.2.0") == "- ~~~markdown\n  example\n\n- Real entry."
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_list_fence_closer_is_at_most_three_spaces_past_the_item(tmp_path):
    text = ("## [0.2.0]\n\n- ~~~markdown\n      ~~~\n  <!-- literal example\n  ~~~\n\n"
            "- Real entry.\n\n## [0.1.0]\n- Old entry.\n")
    assert "Old entry" not in cr.release_notes(text, "0.2.0")
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_only_item_one_interrupts_a_paragraph(tmp_path):
    text = "## [0.2.0]\n\nExample `literal\n2. <!-- literal`\n\n- Real entry.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_triple_backtick_span_is_not_a_fence(tmp_path):
    """#1290: ```example``` closes on its line, so it opens no fence."""
    text = "## [0.2.0]\n\n```example```\n\n- Real entry.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []
    assert cr.release_notes("## [0.2.0]\n```js x\n## h\n```\n- y\n", "0.2.0") == "```js x\n## h\n```\n- y"


def test_a_mixed_delimiter_line_does_not_close_a_fence():
    assert not cr._has_entry("~~~\n~``\n- Hidden entry\n~~~")


def test_an_ordered_item_two_cannot_open_a_fence_inside_a_paragraph():
    assert not cr._has_entry("Example\n2. ~~~\n   <!-- draft\n- Hidden entry\n-->")


def test_a_nested_bullet_after_a_list_item_fence_counts():
    text = "## [0.2.0]\n\n- ```markdown\n  example\n  ```\n\n    - Nested entry.\n"
    assert cr._section_has_entry(text, "0.2.0")


def test_a_nested_bullet_after_a_lazy_continuation_counts():
    text = "## [0.2.0]\n\n1. Top.\nContinuation.\n\n    - Nested entry.\n"
    assert cr._section_has_entry(text, "0.2.0")


def test_an_ordered_item_two_after_a_heading_opens_a_fence(tmp_path):
    text = "## [0.2.0]\n2. ~~~\n   <!-- example\n   ~~~\n\n- Real entry.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_fence_on_a_continuation_line_keeps_the_item(tmp_path):
    text = "## [0.2.0]\n\n1. Top.\n   ~~~\n   example\n   ~~~\n\n    - Nested entry.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_an_ordered_item_two_after_a_comment_line_opens_a_fence(tmp_path):
    text = "## [0.2.0]\n<!-- example -->\n2. ~~~\n   <!-- literal\n   ~~~\n\n- Real entry.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert found == []


def test_a_block_quote_ends_the_list_item():
    text = "## [0.2.0]\n\n1. Top.\n> Quote outside the list.\n\n    - Code example only.\n"
    assert not cr._section_has_entry(text, "0.2.0")


def test_a_block_quote_inside_the_item_keeps_it():
    text = "## [0.2.0]\n\n1. Top.\n   > Quote inside the list.\n\n    - Nested entry.\n"
    assert cr._section_has_entry(text, "0.2.0")


def test_a_fence_indented_less_than_the_item_content_is_outside_the_item():
    text = "## [0.2.0]\n\n1. Top.\n ~~~\n example\n ~~~\n\n    - Code example only.\n"
    assert not cr._section_has_entry(text, "0.2.0")


def test_a_fence_in_an_item_ends_at_the_next_version_heading():
    text = "## [0.2.0]\n\n- Entry.\n\n  ~~~text\n  example\n\n## [0.1.0]\n\n- Old.\n"
    assert cr.release_notes(text, "0.2.0") == "- Entry.\n\n  ~~~text\n  example"


def test_a_thematic_break_ends_the_list_item(tmp_path):
    text = "## [0.2.0]\n\n1. Top.\n---\n\n    - Code example only.\n"
    found, _ = cr.problems("v0.2.0", _project(tmp_path, changelog=text))
    assert any("no entries" in problem for problem in found)


def test_an_unclosed_fence_runs_to_the_end():
    """#1290: an unclosed fence hides the rest of the file, as Markdown renders it."""
    text = "## [0.3.0]\n\n- a\n```\n## [0.2.0]\n- b\n"
    assert cr.release_notes(text, "0.3.0") == "- a\n```\n## [0.2.0]\n- b"


def _release(body: str) -> str:
    """A 0.4.0 section whose ``### Changed`` holds ``body`` and then a real entry, above the 0.3.0 section."""
    return ("# Changelog\n\n<a id='changelog-0.4.0'></a>\n## [0.4.0] - 2026-12-21\n\n### Changed\n\n"
            f"{body}\n\n- **An entry** — the change.\n\n"
            "<a id='changelog-0.3.0'></a>\n## [0.3.0] - 2026-12-01\n\n- Old entry.\n")


_QUOTED_FENCE = "> ```html\n> <!-- a comment the docs show -->\n> <!-- an open one\n> ```"
_CONTAINED = {
    "quote": _QUOTED_FENCE,
    "quote tilde": "> ~~~html\n> <!-- an open one\n> ~~~",
    "item": "- ```html\n  <!-- an open one\n  ```",
    "numbered item": "1. ```html\n   <!-- an open one\n   ```",
    "quote in an item": "- Item.\n\n  > ```html\n  > <!-- an open one\n  > ```",
    "item in a quote": "> - ```html\n>   <!-- an open one\n>   ```",
    "quoted fence and a comment": "> ```html\n> <!-- an open one\n> ```\n\n<!-- a closed one -->\n\n> <!-- quoted -->",
    "an unclosed comment in a quote": "> <!-- an open one\n> more",
    "an unclosed comment in an item": "- <!-- an open one\n  more",
    "an unclosed comment in a quote in an item": "- Item.\n\n  > <!-- an open one",
}


@pytest.mark.parametrize("body", _CONTAINED.values(), ids=_CONTAINED)
def test_a_fence_or_comment_in_a_container_hides_nothing_after_it(tmp_path, body):
    """#2230: a quoted or listed fence is a fence, and a comment in a container ends with it, so the entry after counts."""
    text = _release(body)
    assert cr._section_has_entry(text, "0.4.0")
    assert cr.release_notes(text, "0.4.0") == f"### Changed\n\n{body}\n\n- **An entry** — the change."
    found, _ = cr.problems("v0.4.0", _project(tmp_path, version="0.4.0", changelog=text))
    assert found == []


@pytest.mark.parametrize("body", [
    "> ```md\n> <!-- a comment the docs show -->\n> ```\n\n1. ```md\n   - **Example** — x\n   ```",
    "- ```md\n  - **Example** — x\n  ```",
    "> - ```md\n>   - **Example** — x\n>   ```\n\n- ~~~md\n  * **Example** — y\n  ~~~",
    "- <!--\n  - **Draft** — x\n  -->",
])
def test_a_bullet_in_a_container_fence_or_comment_is_no_entry(tmp_path, body):
    """#2230: the entry check reads fences and comments in a container as a fence and a comment."""
    text = f"# Changelog\n\n## [0.4.0] - 2026-12-21\n\n### Changed\n\n{body}\n\n## [0.3.0] - 2026-12-01\n\n- Old entry.\n"
    assert not cr._section_has_entry(text, "0.4.0")
    found, _ = cr.problems("v0.4.0", _project(tmp_path, version="0.4.0", changelog=text))
    assert any("no entries under '## [0.4.0]'" in p for p in found)


def test_a_quoted_fence_does_not_hide_a_comment_that_follows_the_entry():
    """#2230: a comment left open at the top level still runs to the end of the file, after the entry."""
    text = _release(_QUOTED_FENCE).replace("<a id='changelog-0.3.0'></a>", "<!-- an open one\n<a id='changelog-0.3.0'></a>")
    assert cr._section_has_entry(text, "0.4.0")
    assert "Old entry" in cr.release_notes(text, "0.4.0")


def test_text_after_a_comment_on_a_bullet_line_is_an_entry():
    """The comment is removed from a comment block's line, not the whole line: ``- <!-- note -->Actual change.`` is an entry."""
    assert cr._has_entry("- <!-- editorial note -->Actual change.")
    assert not cr._has_entry("- <!-- editorial note -->")
    text = "# Changelog\n\n## [0.2.0]\n\n- <!-- note -->Actual change.\n\n## [0.1.0]\n\n- Old entry.\n"
    assert cr._section_has_entry(text, "0.2.0")


def test_a_closed_comment_over_several_lines_in_a_paragraph_hides_its_bullet():
    """``Draft <!--`` opens an inline comment, not a block: its indented bullet is still inside it."""
    text = "# Changelog\n\n## [0.2.0]\n\nDraft <!--\n    - Hidden entry\n-->\n\n## [0.1.0]\n\n- Old entry.\n"
    assert not cr._section_has_entry(text, "0.2.0")
    assert cr._section_has_entry(text.replace("-->\n", "-->\n\n- Real entry.\n"), "0.2.0")
    assert cr._has_entry("Draft <!--\n    - Hidden entry\n--> trailing\n- Real entry")


def test_a_bullet_inside_a_multiline_code_span_is_no_entry():
    """A four-space continuation stays in the paragraph, so the bullet is the code span's text."""
    text = "# Changelog\n\n## [0.2.0]\n\nExample `first\n    - Example only\nlast`\n\n## [0.1.0]\n\n- Old entry.\n"
    assert not cr._section_has_entry(text, "0.2.0")
    assert not cr._has_entry("Example `first\n    - Example only\nlast`")
    assert cr._has_entry("Example `first\nlast`\n- Real entry")


@pytest.mark.parametrize("html", [
    "<div>\n<!--\n- Draft entry\n-->\n</div>",
    "<div>\n<!-- note -->\n- Draft entry\n</div>",
])
def test_a_bullet_in_a_raw_html_block_is_no_entry(html):
    """A bullet in a ``<div>`` block is raw HTML, and a browser hides a comment in it; a bullet after the block counts."""
    assert not cr._has_entry(f"### Fixed\n\n{html}")
    assert cr._has_entry(f"### Fixed\n\n{html}\n\n- Real entry")


@pytest.mark.parametrize("html", ["<!-- a --> <!-- b", "<details>\n<!-- start"])
def test_a_comment_an_html_block_leaves_open_hides_the_bullets_up_to_its_end(html):
    """The block ends at its first ``-->`` or a blank line, but its open ``<!--`` goes on in the page up to the next ``-->``."""
    text = f"## [1.0.0]\n\n### Added\n\n{html}\n\n- hidden\n\n-->\n"
    assert not cr._section_has_entry(text, "1.0.0")
    assert cr._section_has_entry(f"{text}\n- Real entry\n", "1.0.0")


def test_a_carriage_return_inside_a_line_does_not_shift_the_lines_read():
    """The text is split at ``\\n``: markdown-it would split a lone ``\\r`` too and number the lines after it one later."""
    assert cr._visible(["a\rb", "```", "x", "```", "y"]) == [True, False, False, False, True]
    assert cr._visible(["a\r", "> ```\r", "> x\r", "> ```\r", "y\r"]) == [True, False, False, False, True]


def test_version_needs_a_changelog_section(tmp_path):
    found, _ = cr.problems("v0.3.0", _project(tmp_path, version="0.3.0"))
    assert any("scriv collect --version 0.3.0" in p for p in found)


def test_uncollected_fragments_block_a_release(tmp_path):
    found, _ = cr.problems("v0.2.0", _project(tmp_path, fragments=["20261101_x.md"]))
    assert any("20261101_x.md" in p for p in found)


def test_main_on_a_ready_tree_prints_the_notes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cr, "PROJECT", _project(tmp_path))
    assert cr.main(["v0.2.0"]) == 0
    assert capsys.readouterr().out == ""
    assert cr.main(["v0.2.0", "--notes"]) == 0
    out = capsys.readouterr()
    assert out.out == "### Added\n\n- **New thing** — it does more.\n"
    assert out.err == ""


@pytest.mark.parametrize("tag, fragments, message", [
    ("v0.2.1", (), "does not match project.version"),
    ("v0.2.0", ("20261101_x.md",), "uncollected fragments: 20261101_x.md"),
])
def test_main_fails_a_tree_that_is_not_ready(tmp_path, monkeypatch, capsys, tag, fragments, message):
    monkeypatch.setattr(cr, "PROJECT", _project(tmp_path, fragments=fragments))
    assert cr.main([tag, "--notes"]) == 1
    out = capsys.readouterr()
    assert out.out == ""   # no notes for a release that does not go ahead
    assert out.err.startswith("::error::")
    assert message in out.err


def test_this_repository_changelog_is_well_formed():
    text = (cr.PROJECT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" in text
    assert text.count("<!-- scriv-insert-here -->") == 1
