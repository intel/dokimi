# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""markdown-it-py as the reference for the Markdown readers of `READERS` (#1672).

`reference(text)` reads the block tokens of CommonMark as line sets (0-based). One function per reader
compares what the reader takes as code, fences, headings and HTML comment blocks with them and returns its
discrepancies as `(kind, place)`, the place being a 1-based line of the document (or, for a heading
the reader offers, its text). `READERS` maps a reader's dotted name to its function: a reader is added
as one function and one entry. The known discrepancies are the rows of data/markdown_reference_baseline.txt.
"""

from __future__ import annotations

import bisect
import hashlib
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt

DATA = Path(__file__).resolve().parent / "data" / "markdown_reference_baseline.txt"

# The baseline only shrinks: a row added, deleted or swapped changes this count or digest, so review sees it.
BASELINE_ROWS = 385
BASELINE_DIGEST = "a2db0a95cbc7"

Place = int | str
Discrepancy = tuple[str, Place]

# Documents with a line break that one reader counts and another may not: a lone CR (markdown-it ends a line there,
# `split("\n")` does not), and the form feed, vertical tab, U+001C, U+0085 and U+2028 that `str.splitlines` takes.
LINE_BREAK_DOCUMENTS = {
    "cr-headings": "# A\r# B\r",
    "cr-heading-and-fence": "x\r## Alpha beta\r\r```\rc\r```\r",
    "cr-then-fence": "a\rb\n```\nx\n```\n## Alpha beta\n",
    "cr-in-fence": "```\nx\ry\n```\n# A\n",
    "cr-comment": "<!--\rc\r-->\r    code\r",
    "form-feed": "a\x0cb\n```\nx\n```\n## Alpha beta\n",
    "vertical-tab": "a\x0bb\n```\nx\n```\n## Alpha beta\n",
    "file-separator": "a\x1cb\n> ```\n> x\n> ```\n## Alpha beta\n",
    "next-line": "a\x85b\n~~~\nx\n~~~\n## Alpha beta\n",
    "line-separator": "a\u2028b\n\n```\nx\u2028y\n```\n## Alpha beta\n",
}

# The generated documents that are not compared, with the reason.
SKIPPED_DOCUMENTS = {"top:thematic_dashes": "it opens with a `---` line, which dokimi reads as front matter by design"}

_MD = MarkdownIt("commonmark")
_CLOSING = re.compile(r"[ \t]+#+[ \t]*$")
_LINE_END = re.compile(r"\r\n|\r|\n")


def md_lines(text: str) -> list[str]:
    """The lines of `text` as markdown-it counts them, whose numbers `reference()` gives: it ends a line at CR LF,
    CR or LF, where `text.split("\\n")` ends one at LF only."""
    return _LINE_END.split(text)


def md_line_starts(text: str) -> list[int]:
    """The offset of each line of `md_lines(text)` in `text`."""
    return [0, *(m.end() for m in _LINE_END.finditer(text))]


def _code_lines(lines: list[str], span: range) -> set[int]:
    return {k for k in span if k < len(lines) and lines[k].strip()}


def reference(text: str) -> dict[str, Any]:
    """Block labels of markdown-it, by 0-based line: `code` (non-blank content lines of fenced and indented
    code), `code_any` (every line of a code block), `fence_content`, `fence_any` (every line of a fence, its
    opener and closer included), `headings` (first line -> (level, text)),
    `heading_any` and `comment` (non-blank lines of an HTML block that starts with `<!--`)."""
    ref: dict[str, Any] = {"code": set(), "code_any": set(), "fence_content": set(), "fence_any": set(),
                           "headings": {}, "heading_any": set(), "comment": set()}
    lines = md_lines(text)
    tokens = _MD.parse(text)
    for i, tok in enumerate(tokens):
        if tok.map:
            _add_block(ref, lines, tok, tokens[i + 1].content.strip() if i + 1 < len(tokens) else "")
    return ref


def _add_block(ref: dict[str, Any], lines: list[str], tok: Any, inner: str) -> None:
    lo, hi = tok.map
    if tok.type == "fence":
        # the content of a fence that ends with a text with no final newline has no newline after its last line
        body = range(lo + 1, lo + 1 + tok.content.count("\n") + bool(tok.content) * (not tok.content.endswith("\n")))
        ref["code_any"].update(range(lo, hi))
        ref["fence_any"].update(range(lo, hi))
        ref["fence_content"].update(body)
        ref["code"] |= _code_lines(lines, body)
    elif tok.type == "code_block":
        ref["code_any"].update(range(lo, hi))
        ref["code"] |= _code_lines(lines, range(lo, hi))
    elif tok.type == "heading_open":
        ref["heading_any"].update(range(lo, hi))
        ref["headings"][lo] = (int(tok.tag[1]), inner)
    elif tok.type == "html_block" and tok.content.lstrip().startswith("<!--"):
        ref["comment"] |= _code_lines(lines, range(lo, hi))


def cut_front_matter(text: str) -> tuple[str, int] | None:
    """The text after a leading front matter block and the number of lines cut; the text itself (0 lines)
    when it opens with no `---` line; None when the block never closes."""
    lines = text.split("\n")
    if lines[0].rstrip("\r") != "---":
        return text, 0
    for k, line in enumerate(lines[1:], 1):
        if line.rstrip("\r") == "---":
            return "\n".join(lines[k + 1:]), k + 1
    return None


def line_starts(text: str) -> list[int]:
    starts, pos = [0], 0
    for line in text.split("\n")[:-1]:
        pos += len(line) + 1
        starts.append(pos)
    return starts


def lines_of(start: int, end: int, starts: list[int]) -> range:
    first = bisect.bisect_right(starts, start) - 1
    last = bisect.bisect_right(starts, max(start, end - 1)) - 1
    return range(first, last + 1)


def _segment_labels(text: str) -> dict[int, str]:
    """The label of each non-blank line: what the span that holds it says (a line two spans share keeps the
    more specific one). Lines are those of `md_lines`, as in `reference()`."""
    from dokimi.novelty import spans

    starts = md_line_starts(text)
    src = md_lines(text)
    label: dict[int, str] = {}
    for span in spans.segment(text):
        kind = span.kind if span.kind in ("code", "heading", "comment") else "text"
        for k in lines_of(span.start, span.end, starts):
            if src[k].strip() and label.get(k) in (None, "text"):
                label[k] = kind
    return label


def _code_rows(label: dict[int, str], ref: dict[str, Any]) -> list[tuple[str, int]]:
    out = []
    for k in sorted(ref["code"]):
        got = label.get(k)
        if got in ("text", "heading", "comment"):
            out.append((f"code-read-as-{got}", k))
        elif got is None:
            out.append(("code-in-no-span", k))
    return out


def _extra_rows(label: dict[int, str], ref: dict[str, Any]) -> list[tuple[str, int]]:
    out = []
    for k, got in sorted(label.items()):
        if got == "code" and k not in ref["code_any"]:
            out.append(("prose-read-as-code", k))
        if got == "heading" and k not in ref["heading_any"]:
            out.append(("not-a-heading-read-as-heading", k))
        if got == "comment" and k not in ref["comment"]:
            out.append(("prose-read-as-comment", k))
    return out


def check_segment(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    label = _segment_labels(text)
    src = md_lines(text)
    rows = _code_rows(label, ref) + _extra_rows(label, ref)
    rows += [(f"heading-read-as-{label.get(k) or 'nothing'}", k) for k in sorted(ref["heading_any"])
             if src[k].strip() and label.get(k) != "heading"]
    rows += [(f"comment-read-as-{label.get(k) or 'nothing'}", k) for k in sorted(ref["comment"])
             if label.get(k) != "comment"]
    return [(kind, k + 1) for kind, k in rows]


def check_split(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    from dokimi.repos.l0 import markdown

    got = {n - 1 for fence in markdown.split(text).fences for n, _ in fence.lines}
    want = ref["fence_content"]
    return ([("fence-line-missed", k + 1) for k in sorted(want - got)]
            + [("not-fenced-read-as-fenced", k + 1) for k in sorted(got - want)])


def _closing_trimmed(heading: str) -> str:
    return " ".join(_CLOSING.sub("", heading).split())


def check_headings(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    from dokimi.novelty import routing

    offered = [_closing_trimmed(h) for h in routing.headings_as_queries(text, limit=10_000)]
    wanted = {k: _closing_trimmed(t) for k, (level, t) in sorted(ref["headings"].items())
              if level in (2, 3) and len(routing.tokenize(t)) >= 2}
    # One for one: a text offered once answers the first heading with that text; the later ones are missed.
    left = Counter(offered)
    missed: list[Discrepancy] = []
    for k, h in wanted.items():
        if left[h] > 0:
            left[h] -= 1
        else:
            missed.append(("h2-h3-missed", k + 1))
    return missed + [("not-a-heading-offered", h) for h, n in left.items() if n > 0]


def _differ(want: set[int], got: set[int], missed: str, extra: str) -> list[Discrepancy]:
    rows: list[Discrepancy] = [(missed, k + 1) for k in sorted(want - got)]
    return rows + [(extra, k + 1) for k in sorted(got - want)]


def check_blocks(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    """The shared reader against reference(), which reads the tokens itself: fence content, code blocks, headings
    (lines, level and text) and comment lines. The readers moved onto it (#1672, step 5) map its blocks to their
    own output and are not compared one by one."""
    from dokimi import markdown_blocks

    blocks = markdown_blocks.read(text)
    lines = md_lines(text)
    body = {k for f in blocks.fences for k in f.body}
    code = markdown_blocks.fenced_lines(blocks.fences) | {k for r in blocks.indented for k in r}
    heads = {k for h in blocks.headings for k in range(h.start, h.end)}
    comment = set().union(*(_code_lines(lines, r) for r in blocks.comments))
    titled = {h.start: (h.level, h.text) for h in blocks.headings}
    return (_differ(ref["fence_content"], body, "fence-line-missed", "not-fenced-read-as-fenced")
            + _differ(ref["code_any"], code, "code-line-missed", "prose-read-as-code")
            + _differ(ref["heading_any"], heads, "heading-line-missed", "not-a-heading-read-as-heading")
            + [("heading-level-or-text-differs", k + 1) for k in sorted(ref["headings"])
               if k in titled and titled[k] != ref["headings"][k]]
            + _differ(ref["comment"], comment, "comment-line-missed", "prose-read-as-comment"))


def check_fenced_view(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    """`skill_markdown.fenced_view` against the fence lines of markdown-it (#1672). A line is dropped as fenced
    when its index in `text.splitlines()` is the first member of none of the tuples; the opener and the closer
    are dropped too, so the lines compared are the whole fence, `reference()`'s `fence_any`. A document line
    that `splitlines` cuts in several (a form feed, a line separator) is dropped when none of its pieces is kept."""
    from dokimi.external import skill_markdown

    kept = {i for i, _ in skill_markdown.fenced_view(text)}
    seen: set[int] = set()
    fenced: set[int] = set()
    line = 0
    for i, piece in enumerate(text.splitlines(keepends=True)):
        (seen if i in kept else fenced).add(line)
        line += piece.endswith(("\n", "\r"))
    got = fenced - seen
    want = ref["fence_any"]
    return ([("fence-line-missed", k + 1) for k in sorted(want - got)]
            + [("not-fenced-read-as-fenced", k + 1) for k in sorted(got - want)])


_CANONICAL_HEADING = re.compile(r"#{1,6} \S[^\r]*")
_SECTION = re.compile(r'<section level="[1-6]" title="[^"]*">')


def _sectioned_lines(text: str) -> set[int] | None:
    """The 0-based lines of `text` that `guidance_format` turns into a `<section>`, read from its rendering: every
    line of the body but the closing tags is a line of the document, in order, after a leading front matter block.
    None when it refuses the file (a line that looks like one of its tags): nothing is rendered to compare."""
    from dokimi.repos import guidance_format

    try:
        rendered = guidance_format.to_format(text, "xml")
    except guidance_format.FormatError:
        return None
    cut = cut_front_matter(text)
    front = cut[1] if cut else 0
    k, sections = front, set()
    for line in rendered.split("\n")[front + 1:-1]:
        if line != "</section>":
            if _SECTION.fullmatch(line):
                sections.add(k)
            k += 1
    return sections


def check_guidance_format(text: str, ref: dict[str, Any]) -> list[Discrepancy]:
    """The sections of `to_format(text, "xml")` against the ATX headings of markdown-it (#1672). Only a canonical
    heading (`#`s, one space, a title, no CR, from the first column) becomes a section, so that `restore` gives the
    file back; a heading in another spelling is its own kind. A Setext heading is no wanted section, and a file
    the reader refuses reports nothing."""
    sectioned = _sectioned_lines(text)
    if sectioned is None:
        return []
    # markdown-it ends a line at CR, LF or CRLF, the reader only at LF: both sides go to markdown-it's lines
    lf_lines = text.split("\n")
    starts = md_line_starts(text)
    atx = [k for k in sorted(ref["headings"]) if k + 1 not in ref["heading_any"] or k + 1 in ref["headings"]]
    # a heading after a lone CR sits inside an LF-terminated line that holds that CR, which is no canonical heading
    canonical = {k for k in atx if _CANONICAL_HEADING.fullmatch(lf_lines[text.count("\n", 0, starts[k])])}
    lf_starts = line_starts(text)
    got = {bisect.bisect_right(starts, lf_starts[n]) - 1 for n in sectioned}
    return ([("heading-not-sectioned", k + 1) for k in sorted(canonical - got)]
            + [("heading-spelling-not-sectioned", k + 1) for k in atx if k not in canonical and k not in got]
            + [("section-not-a-heading", k + 1) for k in sorted(got - set(atx))])


# reader -> (its function, the kinds it can report)
READERS: dict[str, tuple[Callable[[str, dict[str, Any]], list[Discrepancy]], tuple[str, ...]]] = {
    "novelty.spans.segment": (check_segment, tuple(
        [f"code-read-as-{x}" for x in ("text", "heading", "comment")] + ["code-in-no-span", "prose-read-as-code",
         "not-a-heading-read-as-heading"] + [f"heading-read-as-{x}" for x in ("text", "code", "comment", "nothing")]
        + [f"comment-read-as-{x}" for x in ("text", "heading", "code", "nothing")] + ["prose-read-as-comment"])),
    "repos.l0.markdown.split": (check_split, ("fence-line-missed", "not-fenced-read-as-fenced")),
    "novelty.routing.headings_as_queries": (check_headings, ("h2-h3-missed", "not-a-heading-offered")),
    "markdown_blocks.read": (check_blocks, (
        "fence-line-missed", "not-fenced-read-as-fenced", "code-line-missed", "prose-read-as-code",
        "heading-line-missed", "not-a-heading-read-as-heading", "heading-level-or-text-differs",
        "comment-line-missed", "prose-read-as-comment")),
    "external.skill_markdown.fenced_view": (check_fenced_view, ("fence-line-missed", "not-fenced-read-as-fenced")),
    "repos.guidance_format.to_format": (check_guidance_format, (
        "heading-not-sectioned", "heading-spelling-not-sectioned", "section-not-a-heading")),
}


def discrepancies(reader: str, text: str) -> list[Discrepancy]:
    """The discrepancies of one reader on one document, one per (kind, place).

    Only `check_headings` can name one twice: a text offered twice that is no heading gives
    `not-a-heading-offered` with the same place (the text) each time.
    """
    return list(dict.fromkeys(READERS[reader][0](text, reference(text))))


def row_key(reader: str, doc: str, place: Place, kind: str) -> str:
    return f"{reader} | {doc} | {place} | {kind}"


def load_baseline() -> list[str]:
    """The rows of the baseline file, as `reader | document | place | kind`."""
    rows = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            rows.append(line.strip())
    return rows


def digest(rows: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest()[:12]
