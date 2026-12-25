# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Six Markdown readers against markdown-it-py (#1672): which lines are code, fences, headings and HTML comment blocks.

The readers are `novelty.spans.segment`, `repos.l0.markdown.split`, `novelty.routing.headings_as_queries`, the
shared block reader `markdown_blocks.read`, which the readers moved onto it go through, and two readers that stay
their own, `external.skill_markdown.fenced_view` (the lines it drops as fenced) and `repos.guidance_format.to_format`
(the headings it turns into sections: only the canonical ATX spelling, so that `restore` gives the file back).
The inputs are the documents of tests/markdown_constructs.py and every Markdown file of the repository, with a
leading front matter block cut for both sides. The known differences are the rows of
tests/data/markdown_reference_baseline.txt, which only shrinks. Inline structure and the line numbers a reader
reports are not compared. The comparison is in tests/markdown_reference.py.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

from tests import markdown_reference as ref
from tests.markdown_constructs import CLOSER_BASES, LEAVES, documents, white_space_documents

ROOT = Path(__file__).resolve().parents[2]
# A fixture whose front matter is cut off: it has no closing `---` line.
NEVER_CLOSED = ["dokimi/tests/fixtures/task_formats/catalog/skills/dpnp-io/SKILL.md"]
EMPTY: dict[str, Any] = {"code": set(), "code_any": set(), "fence_content": set(), "fence_any": set(),
                         "headings": {}, "heading_any": set(), "comment": set()}
READER_NAMES = sorted(ref.READERS)


def _compared() -> list[Any]:
    return [d for d in documents() if d.id not in ref.SKIPPED_DOCUMENTS]


def _shown(place: ref.Place, text: str) -> str:
    return repr(text.split("\n")[place - 1]) if isinstance(place, int) else repr(place)


def _run(reader: str, name: str, text: str) -> list[ref.Discrepancy]:
    try:
        return ref.discrepancies(reader, text)
    except Exception as exc:
        raise AssertionError(f"{reader} raised on {name}: {exc!r}") from exc


@pytest.mark.parametrize("reader", READER_NAMES)
def test_a_generated_document_differs_from_markdown_it_only_by_a_baseline_row(reader: str) -> None:
    """#1672: a discrepancy with no row fails; so does a row whose discrepancy is gone."""
    known = set(ref.load_baseline())
    seen: set[str] = set()
    problems = []
    for doc in _compared():
        for kind, place in _run(reader, doc.id, doc.text):
            row = ref.row_key(reader, doc.id, place, kind)
            seen.add(row)
            if row not in known:
                problems.append(f"{row}: {_shown(place, doc.text)} in the document {doc.text!r}")
    if problems:
        problems.append("fix the reader; where dokimi differs from CommonMark by design, add the row to "
                        "tests/data/markdown_reference_baseline.txt with a reviewer's say, which changes "
                        "BASELINE_ROWS and BASELINE_DIGEST in tests/markdown_reference.py")
    problems += [f"{row}: the reader agrees with the reference here now, delete its row in "
                 "tests/data/markdown_reference_baseline.txt"
                 for row in sorted(known - seen) if row.startswith(f"{reader} | ")]
    assert not problems, "\n".join(problems)


class MarkdownFiles(NamedTuple):
    files: list[tuple[str, str, int]]  # path, text after the front matter, lines cut
    never_closed: list[str]


@cache
def _repository_markdown() -> MarkdownFiles:
    # The files git does not hide, as tests/test_noqa_reasons.py lists Python files.
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.md"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout
    files, never_closed = [], []
    for rel in sorted(listed.split("\0")):
        if not rel or not (ROOT / rel).is_file():
            continue
        cut = ref.cut_front_matter((ROOT / rel).read_text(encoding="utf-8", errors="replace"))
        if cut is None:
            never_closed.append(rel)
        else:
            files.append((rel, *cut))
    return MarkdownFiles(files, never_closed)


@pytest.mark.parametrize("reader", READER_NAMES)
def test_the_repository_markdown_has_no_discrepancy(reader: str) -> None:
    """#1672: no baseline applies to the repository's own files."""
    problems = []
    for rel, text, cut in _repository_markdown().files:
        problems += [f"{reader}: {rel}:{place + cut if isinstance(place, int) else place} {kind}"
                     for kind, place in _run(reader, rel, text)]
    assert not problems, "\n".join(problems)


def test_the_files_left_out_for_front_matter_that_never_closes_are_known() -> None:
    """#1672: a leading front matter block is cut for both sides; a file whose block never closes is left out, listed."""
    found = _repository_markdown()
    assert len(found.files) > 100
    assert found.never_closed == NEVER_CLOSED


@pytest.mark.parametrize(("text", "want"), [
    ("---\na: 1\n---\nbody\n", ("body\n", 3)),
    ("---\na: 1\n---", ("", 3)),
    ("---\r\na\r\n---\r\nbody", ("body", 3)),
    ("--- x\nbody\n", ("--- x\nbody\n", 0)),
    ("text\n---\n", ("text\n---\n", 0)),
    ("---\na: 1\n", None),
])
def test_cut_front_matter(text: str, want: tuple[str, int] | None) -> None:
    """#1672: a leading front matter block is cut for both sides, up to its closing `---` line."""
    assert ref.cut_front_matter(text) == want


def test_every_baseline_row_names_a_reader_a_generated_document_and_a_kind_it_reports() -> None:
    """#1672, step 2: a row that names no reader, generated document or reportable kind is stale."""
    rows = ref.load_baseline()
    ids = {d.id for d in _compared()}
    stale = []
    for row in rows:
        parts = row.split(" | ", 3)
        if len(parts) != 4 or parts[0] not in ref.READERS or parts[1] not in ids or parts[3] not in ref.READERS[parts[0]][1]:
            stale.append(row)
    assert not stale, "stale rows (a reader, a document or a kind that does not exist): " + "; ".join(stale)
    assert len(set(rows)) == len(rows)


def test_the_baseline_only_shrinks() -> None:
    """#1672, step 2: a baseline that only shrinks; its row count and digest are pinned."""
    rows = ref.load_baseline()
    assert ref.digest(rows) == ref.BASELINE_DIGEST, (
        f"the rows differ from BASELINE_DIGEST in tests/markdown_reference.py: set it to {ref.digest(rows)!r}, and "
        f"BASELINE_ROWS to {len(rows)}; a row swapped for another is a new known difference, which needs a reviewer's say")
    assert len(rows) == ref.BASELINE_ROWS, (
        f"{len(rows)} rows, BASELINE_ROWS is {ref.BASELINE_ROWS}: lower it when rows are deleted; "
        "a new row is a new known difference, which needs a reviewer's say")


@pytest.mark.parametrize(("text", "expected"), [
    ("```python\nx = 1\n\ny = 2\n```\n",
     {"code": {1, 3}, "code_any": set(range(5)), "fence_content": {1, 2, 3}, "fence_any": set(range(5))}),
    ("````\na\n```\nb\n````\n",
     {"code": {1, 2, 3}, "code_any": set(range(5)), "fence_content": {1, 2, 3}, "fence_any": set(range(5))}),
    ("```\na\nb\n", {"code": {1, 2}, "code_any": {0, 1, 2}, "fence_content": {1, 2}, "fence_any": {0, 1, 2}}),
    ("para\n\n    one\n\n    two\n", {"code": {2, 4}, "code_any": {2, 3, 4}}),
    ("## Alpha beta ##\n", {"headings": {0: (2, "Alpha beta")}, "heading_any": {0}}),
    ("Alpha beta\n===\n", {"headings": {0: (1, "Alpha beta")}, "heading_any": {0, 1}}),
    ("<!--\nmid\n-->\n", {"comment": {0, 1, 2}}),
    ("<div>\ninner\n</div>\n", {}),
    ("text\n\n```sh\nx", {"code": {3}, "code_any": {2, 3}, "fence_content": {3}, "fence_any": {2, 3}}),
    ("text\n\n```sh\nx\ny",
     {"code": {3, 4}, "code_any": {2, 3, 4}, "fence_content": {3, 4}, "fence_any": {2, 3, 4}}),
    ("text\n\n~~~\nx", {"code": {3}, "code_any": {2, 3}, "fence_content": {3}, "fence_any": {2, 3}}),
    ("text\r\n\r\n```sh\r\nx", {"code": {3}, "code_any": {2, 3}, "fence_content": {3}, "fence_any": {2, 3}}),
    ("text\n\n```sh\nx\n```",
     {"code": {3}, "code_any": {2, 3, 4}, "fence_content": {3}, "fence_any": {2, 3, 4}}),
    ("text\n\n```sh\n", {"code_any": {2}, "fence_any": {2}}),
    ("x\r## Alpha beta\r\r```\rc\r```\r", {"code": {4}, "code_any": {3, 4, 5}, "fence_content": {4},
                                           "fence_any": {3, 4, 5}, "headings": {1: (2, "Alpha beta")},
                                           "heading_any": {1}}),
    ("<!--\rc\r-->\r", {"comment": {0, 1, 2}}),
], ids=["fence-info", "longer-fence", "open-fence", "indented-code", "atx", "setext", "comment", "html-no-comment",
        "open-fence-no-final-newline", "open-fence-two-lines-no-final-newline", "open-tilde-fence-no-final-newline",
        "open-fence-crlf-no-final-newline", "closed-fence-no-final-newline", "open-fence-no-content", "cr-fence",
        "cr-comment"])
def test_the_reference_reads_blocks_as_commonmark_does(text: str, expected: dict[str, Any]) -> None:
    """#1672: reference() takes fences, indented code, headings and comment blocks as CommonMark does."""
    assert ref.reference(text) == {**EMPTY, **expected}


class _Span(NamedTuple):
    kind: str
    start: int
    end: int


def _fence_closes_on_any_fence_line(text: str) -> list[_Span]:
    spans, pos, fenced = [], 0, False
    for line in text.splitlines(keepends=True):
        is_fence = line.startswith(("```", "~~~"))
        fenced ^= is_fence
        spans.append(_Span("code" if fenced or is_fence else "text", pos, pos + len(line)))
        pos += len(line)
    return spans


def _backtick_fences_only(text: str) -> SimpleNamespace:
    fences: list[SimpleNamespace] = []
    body: list[tuple[int, str]] | None = None
    for n, line in enumerate(text.split("\n"), 1):
        if not line.startswith("```"):
            body = body if body is None else [*body, (n, line)]
        elif body is None:
            body = []
        else:
            fences.append(SimpleNamespace(lines=body))
            body = None
    return SimpleNamespace(fences=fences)


def _every_hash_line(text: str, limit: int = 0) -> list[str]:
    return [m.group(1) for line in text.splitlines() if (m := re.match(r"#{2,3} +(.+)", line))]


def _text_of(doc_id: str) -> str:
    return next(d.text for d in documents() if d.id == doc_id)


def test_the_check_reports_a_fence_that_closes_on_a_shorter_fence_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule #1049 fixed: a four-backtick fence holding three backticks."""
    from dokimi.novelty import spans

    monkeypatch.setattr(spans, "segment", _fence_closes_on_any_fence_line)
    found = ref.discrepancies("novelty.spans.segment", _text_of("top:fence4_holds_fence3"))
    assert ("code-read-as-text", 4) in found


def test_the_check_reports_a_fence_reader_that_knows_no_tilde_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a `split` that knows no `~~~` fence misses its content line."""
    from dokimi.repos.l0 import markdown

    monkeypatch.setattr(markdown, "split", _backtick_fences_only)
    found = ref.discrepancies("repos.l0.markdown.split", _text_of("top:fence_tilde"))
    assert found == [("fence-line-missed", 2)]


def test_the_check_reports_a_heading_offered_from_inside_a_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule #168 fixed: a `##` line in a fence is not a query."""
    from dokimi.novelty import routing

    monkeypatch.setattr(routing, "headings_as_queries", _every_hash_line)
    found = ref.discrepancies("novelty.routing.headings_as_queries", _text_of("top:fence_holds_atx2"))
    assert found == [("not-a-heading-offered", "Alpha beta")]


def test_a_text_offered_twice_that_is_no_heading_is_one_discrepancy(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: one row per (kind, place); the place of a heading offered by mistake is its text."""
    from dokimi.novelty import routing

    monkeypatch.setattr(routing, "headings_as_queries", _every_hash_line)
    found = ref.discrepancies("novelty.routing.headings_as_queries", "```\n## Alpha beta\n## Alpha beta\n```\n")
    assert found == [("not-a-heading-offered", "Alpha beta")]


def _respelled(change: Callable[[Any], Any]) -> Callable[[str], Any]:
    from dokimi import markdown_blocks

    real = markdown_blocks.read
    return lambda text: change(real(text))


@pytest.mark.parametrize(("change", "text", "want"), [
    (lambda b: replace(b, fences=tuple(replace(f, closed=False) for f in b.fences)), "```\nx\n```\n",
     [("not-fenced-read-as-fenced", 3)]),
    (lambda b: replace(b, fences=()), "```\nx\n```\n",
     [("fence-line-missed", 2)] + [("code-line-missed", n) for n in (1, 2, 3)]),
    (lambda b: replace(b, indented=()), "    x\n", [("code-line-missed", 1)]),
    (lambda b: replace(b, headings=tuple(replace(h, end=h.start + 1) for h in b.headings)), "Alpha beta\n---\n",
     [("heading-line-missed", 2)]),
    (lambda b: replace(b, headings=tuple(replace(h, level=3) for h in b.headings)), "## Alpha beta\n",
     [("heading-level-or-text-differs", 1)]),
    (lambda b: replace(b, comments=()), "<!--\nx\n-->\n", [("comment-line-missed", n) for n in (1, 2, 3)]),
    (lambda b: replace(b, comments=(range(2),)), "para\n\n<!-- x -->\n",
     [("comment-line-missed", 3), ("prose-read-as-comment", 1)]),
], ids=["fence-never-closed", "no-fence", "no-indented-code", "setext-one-line", "heading-level", "no-comment",
        "comment-misplaced"])
def test_the_check_reports_a_shared_reader_that_reads_a_block_otherwise(
        monkeypatch: pytest.MonkeyPatch, change: Callable[[Any], Any], text: str, want: list[ref.Discrepancy]) -> None:
    """#1672, step 5: the entry of the shared reader compares its blocks with reference(), which reads the tokens itself."""
    from dokimi import markdown_blocks

    monkeypatch.setattr(markdown_blocks, "read", _respelled(change))
    assert ref.discrepancies("markdown_blocks.read", text) == want


FENCED_VIEW = "external.skill_markdown.fenced_view"
GUIDANCE = "repos.guidance_format.to_format"


def _view_of_every_line(text: str) -> list[tuple[int, str]]:
    return list(enumerate(text.splitlines()))


def test_fenced_view_reads_a_fence_line_inside_an_html_block_as_a_line_of_the_block() -> None:
    """#2211, the input of #2052: CommonMark reads all four lines as one HTML block, and `fenced_view` keeps them."""
    assert ref.discrepancies(FENCED_VIEW, "<div>\n```\n[a](b.md)\n</div>\n") == []


def test_the_check_reports_the_fence_lines_that_fenced_view_keeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a fence read as no fence misses all its lines; one whose opener and closer are kept misses those two."""
    from dokimi.external import skill_markdown

    monkeypatch.setattr(skill_markdown, "fenced_view", _view_of_every_line)
    assert ref.discrepancies(FENCED_VIEW, "```\nx\n```\n") == [("fence-line-missed", n) for n in (1, 2, 3)]
    monkeypatch.setattr(skill_markdown, "fenced_view", lambda text: [(0, "```"), (3, "```")])
    assert ref.discrepancies(FENCED_VIEW, "```\nx\ny\n```\n") == [("fence-line-missed", 1), ("fence-line-missed", 4)]


def test_the_check_reports_prose_that_fenced_view_drops(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a line CommonMark takes as text that `fenced_view` drops as fenced is reported."""
    from dokimi.external import skill_markdown

    monkeypatch.setattr(skill_markdown, "fenced_view", lambda text: [])
    assert ref.discrepancies(FENCED_VIEW, "one\n\n```\nx\n```\ntwo\n") == [
        ("not-fenced-read-as-fenced", n) for n in (1, 2, 6)]


def test_a_document_line_is_fenced_only_when_every_piece_of_it_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: `splitlines` cuts the line `x<FF>y` in two; one piece kept makes the document line kept, so it is missed."""
    from dokimi.external import skill_markdown

    monkeypatch.setattr(skill_markdown, "fenced_view", lambda text: [(1, "x")])
    assert ref.discrepancies(FENCED_VIEW, "```\nx\x0cy\n```\n") == [("fence-line-missed", 2)]


@pytest.mark.parametrize("text", [
    "text\r\n\r\n```\r\nx\r\n```\r\nafter\r\n",
    "a\x0cb\n```\nx\n```\nafter\n",
    "a\u2028b\n\n> ```\n> x\n> ```\n",
    "```\r```\r",
    "a\r```\rx\r```\rb\r",
], ids=["crlf", "form-feed", "line-separator", "cr-empty-fence", "cr-fence"])
def test_fenced_view_indexes_are_compared_by_document_line_not_by_splitlines_index(text: str) -> None:
    """#1672: `fenced_view` counts lines as `splitlines` does, which cuts a line at a form feed or a line separator."""
    assert ref.discrepancies(FENCED_VIEW, text) == []


def test_guidance_format_sections_the_heading_after_an_html_block_that_holds_a_fence_line() -> None:
    """#2212, the input of #2053: the fence line is a line of the HTML block, which ends at the blank line, so it
    hides nothing and `# Real` gets its `<section>`."""
    from dokimi.repos import guidance_format

    text = "<div>\n```\n</div>\n\n# Real\n"
    assert ref.discrepancies(GUIDANCE, text) == []
    assert '<section level="1" title="Real">' in guidance_format.to_format(text, "xml")


def test_guidance_format_opens_no_section_for_a_heading_line_inside_an_html_block() -> None:
    """#2212: a heading line right after an HTML tag line is a line of the HTML block, so it is body text."""
    from dokimi.repos import guidance_format

    assert ref.discrepancies(GUIDANCE, "<div>\n## Alpha beta\n") == []
    assert "<section" not in guidance_format.to_format("<div>\n## Alpha beta\n", "xml")


@pytest.mark.parametrize(("text", "want"), [
    ("# Alpha\n", []),
    ("> # Alpha\n", [("heading-spelling-not-sectioned", 1)]),
    ("- # Alpha\n", [("heading-spelling-not-sectioned", 1)]),
    (" # Alpha\n", [("heading-spelling-not-sectioned", 1)]),
    ("#  Alpha\n", [("heading-spelling-not-sectioned", 1)]),
    ("#\tAlpha\n", [("heading-spelling-not-sectioned", 1)]),
    ("# Alpha\r\n", [("heading-spelling-not-sectioned", 1)]),
    ("#\n", [("heading-spelling-not-sectioned", 1)]),
    ("Alpha\n===\n", []),
    ("#hashtag\n", []),
    ("```\n# Alpha\n```\n", []),
    ("<!--\n# Alpha\n-->\n", []),
    ("---\ntitle: x\n---\n# Alpha\n\n## Beta\n", []),
    ("# Alpha\n</section>\n", []),
], ids=["canonical", "quote", "bullet", "indent1", "two-spaces", "tab", "cr", "empty", "setext", "no-space", "fence",
        "comment", "front-matter", "refused"])
def test_the_canonical_atx_spelling_alone_is_a_wanted_section(text: str, want: list[ref.Discrepancy]) -> None:
    """#1672: only `#`s from the first column, one space and a title become a section; another ATX spelling is its own kind."""
    assert ref.discrepancies(GUIDANCE, text) == want


@pytest.mark.parametrize(("text", "want"), [
    ("# A\r# B\r", [("heading-spelling-not-sectioned", 1), ("heading-spelling-not-sectioned", 2)]),
    ("x\r# A\n", [("heading-spelling-not-sectioned", 2)]),
    ("a\r# A\r\n# B\n", [("heading-spelling-not-sectioned", 2)]),
    ("a\r\n# A\n\n# B\r# C\n", [("heading-spelling-not-sectioned", 4), ("heading-spelling-not-sectioned", 5)]),
], ids=["cr-headings", "cr-then-heading", "mixed-1", "mixed-2"])
def test_a_standalone_cr_ends_a_line_of_the_reference_and_not_of_guidance_format(
        text: str, want: list[ref.Discrepancy]) -> None:
    """#1672: markdown-it ends a line at a lone CR, the reader only at LF; places are lines of markdown-it."""
    assert ref.discrepancies(GUIDANCE, text) == want


@pytest.mark.parametrize(("text", "want"), [
    ("# A\r# B\r", []),
    ("x\r## Alpha beta\r\r```\rc\r```\r", []),
    ("a\rb\n```\nx\n```\n## Alpha beta\n", []),
    ("<!--\rc\r-->\r    code\r", [("code-read-as-text", 4)]),
], ids=["cr-headings", "cr-heading-and-fence", "cr-then-fence", "cr-comment-then-indented-code"])
def test_segment_is_compared_on_the_lines_of_markdown_it_where_a_lone_cr_ends_one(
        text: str, want: list[ref.Discrepancy]) -> None:
    """#2237: markdown-it ends a line at a lone CR; the spans of `segment` are read on its lines, so the check neither
    raises nor reports a line of one side against a line of the other. Indented code right after a comment is
    read as text by design (the `pair` group of the baseline)."""
    assert ref.discrepancies("novelty.spans.segment", text) == want


@pytest.mark.parametrize("reader", READER_NAMES)
@pytest.mark.parametrize("text", list(ref.LINE_BREAK_DOCUMENTS.values()), ids=list(ref.LINE_BREAK_DOCUMENTS))
def test_every_reader_is_compared_on_a_document_with_a_lone_cr_or_another_line_break_python_knows(
        reader: str, text: str) -> None:
    """#2237: a lone CR, a form feed, a vertical tab, U+001C, U+0085 or U+2028 raises in no check, and every row names
    a kind the reader reports and, for a line, a line of markdown-it's reading of the document."""
    found = _run(reader, repr(text), text)
    lines = len(ref.md_lines(text))
    assert all(kind in ref.READERS[reader][1] and (not isinstance(place, int) or 1 <= place <= lines)
               for kind, place in found), found


@pytest.mark.parametrize("name", sorted(ref.LINE_BREAK_DOCUMENTS))
def test_the_shared_reader_and_the_reference_count_the_same_lines_after_a_line_break(name: str) -> None:
    """#2237: `check_blocks` keeps the non-blank code and comment lines on markdown-it's lines, as `reference()` does,
    so the shared reader, which reads the same tokens, differs in none."""
    assert ref.discrepancies("markdown_blocks.read", ref.LINE_BREAK_DOCUMENTS[name]) == []


def test_a_heading_spelling_that_guidance_format_does_section_is_not_reported_as_unsectioned(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: the kind names a spelling left as body text; one the reader turns into a section is no such row."""
    from dokimi.repos import guidance_format

    rendered = '<guidance>\n<section level="1" title="Alpha">\n</section>\n\n</guidance>'
    monkeypatch.setattr(guidance_format, "to_format", lambda text, fmt: rendered)
    assert ref.discrepancies(GUIDANCE, " # Alpha\n") == []


def test_the_check_reports_a_heading_that_guidance_format_gives_no_section(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a canonical heading with no `<section>` in the rendering is reported, with the lines of a front matter block counted."""
    from dokimi.repos import guidance_format

    monkeypatch.setattr(guidance_format, "to_format", lambda text, fmt: f"<guidance>\n{text}\n</guidance>")
    assert ref.discrepancies(GUIDANCE, "# Alpha\n\n## Beta\n") == [
        ("heading-not-sectioned", 1), ("heading-not-sectioned", 3)]


def test_the_check_reports_a_section_over_a_line_that_is_no_heading(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a section opened for a line of a fence is reported, and a heading in a section is not."""
    from dokimi.repos import guidance_format

    def sections_everywhere(text: str, fmt: str) -> str:
        body = [f'<section level="1" title="{line[2:]}">' if line.startswith("# ") else line
                for line in text.split("\n")]
        return "\n".join(["<guidance>", *body, "</guidance>"])

    monkeypatch.setattr(guidance_format, "to_format", sections_everywhere)
    assert ref.discrepancies(GUIDANCE, "```\n# Alpha\n```\n\n# Beta\n") == [("section-not-a-heading", 2)]


def _first_line_of_a_heading_only(text: str) -> list[_Span]:
    lines = text.splitlines(keepends=True)
    return [_Span("heading", 0, len(lines[0])), _Span("sentence", len(lines[0]), len(text))]


def test_the_check_reports_the_later_lines_of_a_heading_read_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: every line of a heading counts, not only its first: a setext heading of two lines and its underline."""
    from dokimi.novelty import spans

    monkeypatch.setattr(spans, "segment", _first_line_of_a_heading_only)
    found = ref.discrepancies("novelty.spans.segment", _text_of("top:setext2_two_lines"))
    assert found == [("heading-read-as-text", 2), ("heading-read-as-text", 3)]


def test_the_check_reports_an_html_comment_the_reader_drops(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: an HTML comment block the reader gives no span is reported, line by line."""
    from dokimi.novelty import spans

    real = spans.segment
    monkeypatch.setattr(spans, "segment", lambda text: [s for s in real(text) if s.kind != "comment"])
    found = ref.discrepancies("novelty.spans.segment", _text_of("top:html_comment_lines"))
    assert found == [("comment-read-as-nothing", n) for n in (1, 2, 3)]


def test_the_check_reports_prose_read_as_an_html_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a comment span over a line CommonMark takes as prose is reported; a real comment block is not."""
    from dokimi.novelty import spans

    monkeypatch.setattr(spans, "segment", lambda text: [_Span("comment", 0, len(text))])
    assert ref.discrepancies("novelty.spans.segment", _text_of("top:para")) == [("prose-read-as-comment", 1)]
    assert ref.discrepancies("novelty.spans.segment", _text_of("top:html_comment_lines")) == []


def test_the_check_matches_offered_headings_one_for_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a text two headings share, offered once, leaves the second missed; offered twice for one heading, once too many."""
    from dokimi.novelty import routing

    monkeypatch.setattr(routing, "headings_as_queries", lambda text, limit=0: ["Alpha beta"])
    missing = ref.discrepancies("novelty.routing.headings_as_queries", "## Alpha beta\n\nAlpha beta\n---\n")
    assert missing == [("h2-h3-missed", 3)]
    monkeypatch.setattr(routing, "headings_as_queries", _every_hash_line)
    excess = ref.discrepancies("novelty.routing.headings_as_queries", "## Alpha beta\n\n```\n## Alpha beta\n```\n")
    assert excess == [("not-a-heading-offered", "Alpha beta")]


def test_a_title_offered_on_one_line_matches_a_setext_title_of_two_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: runs of white space, a line break included, are one space on both sides; a title that differs in a word is not equal."""
    from dokimi.novelty import routing

    text = "Alpha beta\ngamma delta\n---\n"
    reader = "novelty.routing.headings_as_queries"
    monkeypatch.setattr(routing, "headings_as_queries", lambda body, limit=0: ["Alpha beta gamma delta"])
    assert ref.discrepancies(reader, text) == []
    monkeypatch.setattr(routing, "headings_as_queries", lambda body, limit=0: ["Alpha beta gamma omega"])
    assert ref.discrepancies(reader, text) == [("h2-h3-missed", 1), ("not-a-heading-offered", "Alpha beta gamma omega")]


HEADING_SPELLINGS = {
    "atx_tab_after": "##\tAlpha beta\n",
    "atx_nbsp_after": "##\u00a0Alpha beta\n",
    "atx_two_spaces": "##  Alpha beta\n",
    "atx_empty": "##\n",
    "atx_empty_closed": "## ##\n",
    "atx_trailing_spaces": "## Alpha beta   \n",
    "atx_closed_no_space": "## Alpha beta##\n",
    "atx_escaped": "\\## Alpha beta\n",
    "atx_indent4": "    ## Alpha beta\n",
    "atx_tab": "\t## Alpha beta\n",
    "atx_after_para": "alpha beta\n## Alpha beta\n",
    "atx_seven": "####### Alpha beta\n",
    "atx_crlf": "## Alpha beta\r\n\r\ntext\r\n",
    "atx_in_comment": "<!--\n## Alpha beta\n-->\n",
    "atx_in_div": "<div>\n\n## Alpha beta\n\n</div>\n",
    "atx_after_table": "| a | b |\n|---|---|\n| 1 | 2 |\n## Alpha beta\n",
    "atx_frontmatter_like": "---\ntitle: x\n---\n## Alpha beta\n",
    "atx3_trailing_hash_text": "### Alpha beta #1\n",
    "setext_one_dash": "Alpha beta\n-\n",
    "setext_two_dashes": "Alpha beta\n--\n",
    "setext_trailing_spaces": "Alpha beta\n---   \n",
    "setext_trailing_tab": "Alpha beta\n---\t\n",
    "setext_indented_underline": "Alpha beta\n   ---\n",
    "setext_underline_indent4": "Alpha beta\n    ---\n",
    "setext_spaced_dashes": "Alpha beta\n- - -\n",
    "setext_text_indent3": "   Alpha beta\n---\n",
    "setext_after_blank_rule": "alpha beta\n\n---\nAlpha beta\n",
    "setext_lazy_quote": "> alpha beta\nAlpha beta\n---\n",
    "setext_list_then_dashes": "- alpha beta\n---\n",
    "setext_crlf": "Alpha beta\r\n---\r\n",
    "setext_after_fence": "```\ncode\n```\nAlpha beta\n---\n",
    "setext_in_comment": "<!--\nAlpha beta\n---\n-->\n",
    "setext_table_like": "Alpha | beta\n---\n",
    "setext_equals_then_dashes": "Alpha beta\n===\n---\n",
}


@pytest.mark.parametrize("name", sorted(HEADING_SPELLINGS))
def test_the_heading_reader_agrees_with_markdown_it_on_a_spelling_of_a_heading(name: str) -> None:
    """#1672: the headings offered are the level 2 and 3 headings of markdown-it, for each spelling."""
    assert ref.discrepancies("novelty.routing.headings_as_queries", HEADING_SPELLINGS[name]) == []


def _raises(text: str, reference: dict[str, Any]) -> list[ref.Discrepancy]:
    raise ValueError("boom")


def test_a_reader_that_raises_fails_both_checks_and_names_the_document_and_the_file(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1672: a reader that raises on a document fails the test and names it; no row waives a crash."""
    reader = "repos.l0.markdown.split"
    monkeypatch.setitem(ref.READERS, reader, (_raises, ref.READERS[reader][1]))
    doc_id = _compared()[0].id
    with pytest.raises(AssertionError) as generated:
        test_a_generated_document_differs_from_markdown_it_only_by_a_baseline_row(reader)
    assert f"{reader} raised on {doc_id}" in str(generated.value)
    path = _repository_markdown().files[0][0]
    with pytest.raises(AssertionError) as files:
        test_the_repository_markdown_has_no_discrepancy(reader)
    assert f"{reader} raised on {path}" in str(files.value)


@pytest.mark.parametrize("reader", READER_NAMES)
@pytest.mark.parametrize("text", [
    "text\n\n```sh\nx",
    "text\n\n```sh\nx\ny",
    "text\n\n~~~\nx",
    "text\r\n\r\n```sh\r\nx",
    "> ```sh\n> x",
], ids=["one-line", "two-lines", "tilde", "crlf", "in-a-quote"])
def test_a_document_that_ends_inside_a_fence_with_no_final_newline_has_no_discrepancy(reader: str, text: str) -> None:
    """#1706: the last line of an unclosed fence is a content line of the reference, so no reader is reported for it."""
    assert ref.discrepancies(reader, text) == []


def test_every_kept_line_of_the_baseline_sits_under_a_group_header_and_gives_a_reason() -> None:
    """#1672, step 3: a `# kept:` line follows a group header at once and has a reason, so a deletion cannot strand it."""
    lines = ref.DATA.read_text(encoding="utf-8").splitlines()
    kept = [k for k, line in enumerate(lines) if line.startswith("# kept:")]
    assert kept
    for k in kept:
        assert re.fullmatch(r"# \S+ \| \S+ \| \S+: \d+ rows", lines[k - 1]), f"line {k + 1}: no group header above it"
        assert lines[k][len("# kept:"):].strip(), f"line {k + 1}: no reason after the colon"


def test_every_group_of_the_baseline_is_kept_with_a_reason_or_open_with_its_issue() -> None:
    """#1672: a group header is followed by a `# kept:` reason or an `# open:` issue, so no group is left unexplained."""
    lines = ref.DATA.read_text(encoding="utf-8").splitlines()
    headers = [k for k, line in enumerate(lines) if re.fullmatch(r"# \S+ \| \S+ \| \S+: \d+ rows", line)]
    assert headers
    for k in headers:
        below = lines[k + 1]
        assert below.startswith("# kept:") or re.match(r"# open: #\d+ \S", below), f"line {k + 1}: no kept or open line"


def test_the_generated_set_is_stable() -> None:
    """#1672: the generator returns the same documents, with unique ids that carry no sequence number."""
    first = documents()
    assert len(first) == 36 * 6 + 36 * 3 + 11 * 11 * 2 + 5 * 11 + 13 * 2 + (5 * 2 + 2) + 4 * 2 + 3 * 4 * 2
    assert len({d.id for d in first}) == len(first)
    assert first == documents()
    ids = {d.id for d in first}
    assert {"top:atx2", "quote:fence3", "indent2:setext1", "pair:para+atx2:blank", "pair:para+atx2:adjacent",
            "wsindent:tab:fence3", "wsquote:space_tab:fence_tilde", "wsnested:tab_between:fence3",
            "wsitem:after_blank_then_outer:fence3", "wsclose:quote_space4:fence_tilde"} <= ids


AXIS_FAMILIES = {"wsindent": 5 * 11, "wsquote": 13 * 2, "wsnested": 5 * 2 + 2, "wsitem": 4 * 2, "wsclose": 3 * 4 * 2}
AXIS_DOCUMENTS = 125


def test_the_white_space_axis_has_the_documents_of_each_family() -> None:
    """#1672: five families of generated documents follow the 566 of the first set, each with its count."""
    assert sum(AXIS_FAMILIES.values()) == AXIS_DOCUMENTS
    everything = documents()
    for family, count in AXIS_FAMILIES.items():
        assert sum(d.id.startswith(f"{family}:") for d in everything) == count, family
    assert [d.id for d in everything[566:]] == [d.id for d in white_space_documents()]


def test_the_no_break_space_and_tab_spellings_of_the_axis_hold_their_character() -> None:
    """#1672: an editor that normalises white space cannot empty the axis unseen: a spelling named nbsp or tab holds it."""
    axis = white_space_documents()
    assert len(axis) == AXIS_DOCUMENTS
    for doc in axis:
        spelling = doc.id.split(":")[1]
        assert ("\u00a0" in doc.text) == ("nbsp" in spelling), doc.id
        assert ("\t" in doc.text) == ("tab" in spelling), doc.id
    assert sum("nbsp" in d.id.split(":")[1] for d in axis) == 11 + 2 + 3 * 2


def _squeezed(line: str) -> str:
    return "".join(line.split())


def test_a_closing_line_document_differs_from_its_base_document_in_that_line_only() -> None:
    """#1672: `wsclose` respells the closing line of a fence and nothing else; the line after it is the same text."""
    closers = [d for d in white_space_documents() if d.id.startswith("wsclose:")]
    assert len(closers) == AXIS_FAMILIES["wsclose"]
    for doc in closers:
        container, name = doc.id.split(":")[1].split("_")[0], doc.id.split(":")[2]
        base = CLOSER_BASES[container]
        plain = [base + ln for ln in LEAVES[name]] + [base + "after text"]
        lines = doc.text.split("\n")
        assert lines[-1] == "" and len(lines) - 1 == len(plain), doc.id
        closing = len(plain) - 2
        assert lines[:closing] == plain[:closing], doc.id
        assert lines[closing] != plain[closing], doc.id
        assert _squeezed(lines[closing]) == _squeezed(plain[closing]), doc.id
        assert lines[closing + 1] == plain[closing + 1], doc.id
