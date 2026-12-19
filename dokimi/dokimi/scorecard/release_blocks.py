# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read one published quickstart block from a Markdown document or a rendered HTML page (#1996)."""

from __future__ import annotations

import re
from html.parser import HTMLParser

from dokimi import markdown_blocks

from .release_sources import EvidenceError, _Lead, fenced_block, is_html_document

_DIRECTIVE = re.compile(r"\.\. [A-Za-z][A-Za-z0-9_-]*::")
_SUFFIXES = (
    ((".rst", ".rst.txt"), "reStructuredText"),
    ((".adoc", ".asciidoc"), "AsciiDoc"),
    ((".ipynb",), "a Jupyter notebook"),
)
_HIDING = {"template", "noscript", "script", "style"}  # html.parser reads script and style as text: no <pre> start tag comes from them, but a <pre> holds their text.
_RCDATA = {"textarea", "title"}  # A browser reads their content as text; older html.parser releases report a tag in it.
_NUMBERS = {"linenos", "linenodiv"}
_INLINE_NUMBERS = {"linenos", "lineno"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def quickstart_block(source: str, content: str, index: int) -> str:
    """The text of block ``index`` (1-based) of ``content``, read as its own format says; ``source`` is its name."""
    if is_html_document(content):
        return _html_block(content, index)
    if markup := _other_markup(source, content):
        raise EvidenceError("INCONCLUSIVE", f"source is {markup}, which the check does not read; "
                            "name its rendered HTML page or a Markdown file")
    return fenced_block(content, index)


def _other_markup(source: str, content: str) -> str | None:
    name = source.lower()
    for suffixes, label in _SUFFIXES:
        if name.endswith(suffixes):
            return label
    return "reStructuredText" if _has_directive(content) else None


def _has_directive(content: str) -> bool:
    fenced: set[int] = set()
    text = markdown_blocks.lines(content)
    for fence in markdown_blocks.read(content).fences:
        if text[fence.start].lstrip(" ").startswith("```"):
            fenced.update(fence.lines)
    return any(_DIRECTIVE.match(line) for number, line in enumerate(text) if number not in fenced)


class _Pre(HTMLParser):
    """The text of each ``<pre>`` a reader sees, in document order."""

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[str] = []
        self.open: list[str] | None = None
        self._stack: list[tuple[str, str]] = []  # (tag, "hide" | "numbers" | "lineno" | "pre" | "")
        self._unseen = 0
        self._numbers = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            if tag == "br":
                self.handle_data("\n")
            return
        classes = set(" ".join(value or "" for name, value in attrs if name == "class").split())
        if self.open is None:
            self._end_omitted(tag)
        if tag in _HIDING or (tag in _RCDATA and self.open is None) or any(name == "hidden" for name, _ in attrs):
            kind = "hide"
        elif self.open is not None:
            kind = "lineno" if classes & _INLINE_NUMBERS else ""
        elif classes & _NUMBERS:
            kind = "numbers"
        else:
            kind = "pre" if tag == "pre" and not self._unseen else ""
        if kind in {"hide", "numbers"}:
            self._unseen += 1
        if kind == "pre":
            self.open = []
        if kind == "lineno":
            self._numbers += 1
        self._stack.append((tag, kind))

    def _end_omitted(self, tag: str) -> None:
        """A start tag that HTML says ends a hidden ``<p>`` or ``<li>`` whose end tag is omitted."""
        root = next((i for i, (_, kind) in enumerate(self._stack) if kind == "hide"), None)
        if root is None:
            return
        opened = self._stack[root][0]
        # mutation-ok[drop-clause]: a <pre> start tag is in _P_BLOCKS, so a tag that is not a block never decides which <pre> is seen.
        closes_paragraph = opened == "p" and tag in _Lead._P_BLOCKS
        closes_item = opened == "li" and tag == "li" and not any(t in _Lead._LISTS for t, _ in self._stack[root + 1:])
        if closes_paragraph or closes_item:
            while len(self._stack) > root:
                _, kind = self._stack.pop()
                if kind in {"hide", "numbers"}:
                    self._unseen -= 1

    def handle_endtag(self, tag: str) -> None:
        at = next((i for i in reversed(range(len(self._stack))) if self._stack[i][0] == tag), None)
        if at is None:
            return
        if self.open is not None and at < next(i for i, (_, k) in enumerate(self._stack) if k == "pre"):
            return  # An end tag of an ancestor does not close an open <pre>.
        while len(self._stack) > at:
            _, kind = self._stack.pop()
            if kind in {"hide", "numbers"}:
                self._unseen -= 1
            elif kind == "lineno":
                self._numbers -= 1
            elif kind == "pre" and self.open is not None:  # mutation-ok[drop-clause]: "pre" is on the stack only while open is a list; the clause is for mypy.
                text = "".join(self.open)
                self.blocks.append(text[1:] if text.startswith("\n") else text)
                self.open = None

    def handle_data(self, data: str) -> None:
        if self.open is not None and not self._numbers and not self._unseen:
            self.open.append(data)


def _html_block(content: str, index: int) -> str:
    page = _Pre()
    page.feed(content.replace("\r\n", "\n").replace("\r", "\n"))
    page.close()  # mutation-ok[delete-statement]: close() only flushes text after the last tag, which is in no block.
    if index <= len(page.blocks):
        return page.blocks[index - 1]
    if page.open is not None:
        found = len(page.blocks) + 1
        raise EvidenceError("INCONCLUSIVE", f"HTML <pre> block {found} is not closed"
                            + (f", so block {index} cannot be read" if index != found else ""))
    raise EvidenceError("FAIL", f"HTML document has no <pre> block {index}")
