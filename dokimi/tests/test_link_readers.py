# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Each reader of the package that finds the links of a Markdown text, against the link tokens of markdown-it-py (#2250).

A reader gets every document of `markdown_links`; those whose links differ from markdown-it-py's are its rows of
`DIFFERS`, which only shrinks: a reader that starts to agree on one fails until the row goes, and a new difference
fails too. A module with a link pattern is in `PATTERNS`, so a new one shows in review.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from dokimi import llms_txt, visibility
from dokimi.external.link_files import _link_files
from dokimi.external.online_checks import extract_urls
from dokimi.external.skill_markdown import link_pieces, link_view
from dokimi.memory.store import MemoryStore
from dokimi.repos.l0.markdown import split
from tests.markdown_links import HTML_BLOCKS, LINKS, NOT_LINKS, as_href, reference_links

PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
FILE, URL = "guide.md", "https://docs.python.org/3/"
DOCUMENTS = NOT_LINKS | HTML_BLOCKS | LINKS
INDENTED = {"indented-code", "indented-code-in-an-item", "indented-code-in-a-quote"}
INLINE_HTML = {"autolink", "tag-attribute", "tag-attribute-alone"}
COMMENTS = {"comment-alone", "comment-in-a-sentence", "comment-over-lines"}
DEFINITIONS = {name for name in HTML_BLOCKS if name.startswith("definition")}


def _llms_txt_links(text: str) -> list[str]:
    lines, code_lines = llms_txt._structure_lines(llms_txt._mask_indented_code(text), keep_code=True)
    return [target for _, _, target, _ in llms_txt._links("\n".join(lines), code_lines)]


# reader -> (what it reads in a text, the destination of its documents: a file, or a URL for a reader of URLs only)
READERS: dict[str, tuple[Callable[[str], list[str]], str]] = {
    "external.skill_markdown.link_view": (lambda t: link_pieces([line for _, line in link_view(t)])[0], FILE),
    "external.link_files._link_files": (lambda t: [f for f in _link_files(t) if f], FILE),
    "external.online_checks.extract_urls": (extract_urls, URL),
    "llms_txt._links": (_llms_txt_links, FILE),
    "memory.store.MemoryStore.markdown_targets": (lambda t: [m[1] for m in MemoryStore.markdown_targets(t)], FILE),
    "repos.l0.markdown.split": (lambda t: [link[1] for link in split(t).links], FILE),
    "visibility._links": (lambda t: [e["target"] for e in visibility._links("README.md", t.splitlines(), {FILE})], FILE),
}

# The documents on which a reader's links are not markdown-it-py's.
DIFFERS: dict[str, set[str]] = {
    # On purpose: `bundle-file-unreferenced` asks whether any text names a file (docs/external-content.md).
    "external.link_files._link_files": INDENTED | INLINE_HTML | COMMENTS | (set(HTML_BLOCKS) - {"definition-under-the-tag"})
        | {"bracket-in-a-tag-of-the-label", "comment-in-the-label"},
    "external.online_checks.extract_urls": INDENTED | INLINE_HTML | COMMENTS | set(HTML_BLOCKS)
        | {"definition-in-indented-code", "definition-in-a-comment", "tag-beside"},
    # #780
    "memory.store.MemoryStore.markdown_targets": (INDENTED - {"indented-code"}) | INLINE_HTML | (set(HTML_BLOCKS) - {"2-comment"})
        | {"bracket-in-a-tag-of-the-label"},
    "visibility._links": INDENTED | INLINE_HTML | COMMENTS | (set(HTML_BLOCKS) - DEFINITIONS)
        | {"two-backtick-span", "bracket-in-a-tag-of-the-label", "comment-in-the-label", "definition", "definition-after-a-comment"},
}
# The rows only shrink: one added changes this count, so review sees it.
DIFFERING_ROWS = 106

# The modules with a `](` in a pattern: those of a reader above, and those that find no link of a document.
PATTERNS = {
    "external/online_checks.py", "external/skill_markdown.py", "memory/store.py", "repos/l0/markdown.py", "visibility.py",
    "external/finding_lines.py",  # the line of a link that link_view gave, in the same view
    "external/bundle_refs.py",  # drops the folder destinations of _link_files from the text
    "repos/l0/dependency_cues.py",  # drops destinations from text markdown_masks.shown gave
    "repos/replay/authoring_prompt.py",  # drops each link to the change from a prompt, wherever it is
    "commands/opportunities.py", "external/frontmatter_shape.py",  # whether one string starts with a link
}


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_reader_finds_the_links_markdown_it_reads_but_for_its_listed_documents(reader: str) -> None:
    """#2250: indented code, an autolink, a tag, a comment, an HTML block, and a link beside each."""
    read, destination = READERS[reader]
    differs = set()
    for name, document in DOCUMENTS.items():
        text = document.format(destination)
        if sorted({as_href(link) for link in read(text)}) != reference_links(text):
            differs.add(name)
    listed = DIFFERS.get(reader, set())
    assert sorted(differs - listed) == [], f"{reader}: read the links from markdown-it-py's reading (repos/l0/markdown_masks.py)"
    assert sorted(listed - differs) == [], f"{reader}: agrees now, take these out of DIFFERS and lower DIFFERING_ROWS"


def test_the_listed_differences_only_shrink() -> None:
    """#2250: the count of rows is pinned, and each belongs to a reader and a document that exist."""
    assert set(DIFFERS) <= set(READERS)
    assert set().union(*DIFFERS.values()) <= set(DOCUMENTS)
    assert sum(map(len, DIFFERS.values())) == DIFFERING_ROWS


def test_every_module_with_a_link_pattern_is_listed() -> None:
    """#2250: a new module that spells `](` in a pattern fails until it is a reader of the check above or has a reason."""
    spelled = re.compile(r"\\\](?:\(\?:)?\\\(")
    found = {p.relative_to(PACKAGE).as_posix() for p in PACKAGE.rglob("*.py") if spelled.search(p.read_text(encoding="utf-8"))}
    assert found == PATTERNS
