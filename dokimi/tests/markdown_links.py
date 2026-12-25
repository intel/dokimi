# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Documents that write a link where CommonMark reads none, and the links markdown-it-py reads (#2250).

`NOT_LINKS` and `LINKS` map a name to a text with `{0}` where the destination goes. `reference_links` gives the
destinations of the link, image and definition tokens of markdown-it-py, which a reader's own list is compared with.
"""

from __future__ import annotations

from typing import Any

from markdown_it import MarkdownIt
from markdown_it.token import Token

_MD = MarkdownIt("commonmark")

NOT_LINKS = {
    "indented-code": "Text.\n\n    [x]({0})\n",
    "indented-code-in-an-item": "- Item.\n\n      [x]({0})\n",
    "indented-code-in-a-quote": "> Quoted.\n>\n>     [x]({0})\n",
    "autolink": "See <https://example.invalid/[x]({0})> here.\n",
    "tag-attribute": 'See <a title="[x]({0})">y</a> here.\n',
    "tag-attribute-alone": '<a title="[x]({0})">y</a>\n',
    "comment-alone": "<!-- [x]({0}) -->\n",
    "comment-in-a-sentence": "See <!-- [x]({0}) --> here.\n",
    "comment-over-lines": "See <!-- one\n[x]({0})\nthree --> here.\n",
    "two-backtick-span": "See ``[x]({0})`` here.\n",
    "definition-in-indented-code": "Text.\n\n    [k]: {0}\n\n[k]\n",
    "definition-in-a-comment": "<!--\n[k]: {0}\n-->\n\n[k]\n",
}

LINKS = {
    "paragraph": "See [x]({0}) here.\n",
    "item": "- See [x]({0}).\n",
    "quote": "> See [x]({0}).\n",
    "heading": "## See [x]({0})\n",
    "table-cell": "| a | b |\n|---|---|\n| [x]({0}) | c |\n",
    "tag-in-the-label": "See [<b>x</b>]({0}).\n",
    "tag-beside": "See <b>[x]({0})</b><br>\n",
    "autolink-beside": "See <https://example.invalid/a> [x]({0}).\n",
    "bracket-in-a-tag-of-the-label": 'See [x <i title="]">y</i>]({0}).\n',
    "comment-in-the-label": "See [x <!-- ] -->]({0}).\n",
    "definition": "[k]: {0}\n\nSee [k].\n",
    "definition-after-a-comment": "<!-- c -->\n[k]: {0}\n\nSee [k].\n",
    "paragraph-indented-four-columns": "Text\n    [x]({0})\n",
}


def as_href(destination: str) -> str:
    """A destination as a reader gives it (`<...>` kept) as the `href` markdown-it-py writes for it."""
    bare = destination[1:-1] if destination.startswith("<") and destination.endswith(">") else destination
    return _MD.normalizeLink(bare)


def reference_links(text: str) -> list[str]:
    """The distinct destinations markdown-it-py reads in `text`, sorted: of a link that is no autolink, an image and a
    reference definition."""
    env: dict[str, Any] = {}
    found: set[str] = set()

    def walk(tokens: list[Token]) -> None:
        for tok in tokens:
            if tok.type == "image" or (tok.type == "link_open" and tok.markup != "autolink"):
                found.add(str(tok.attrs["src" if tok.type == "image" else "href"]))
            walk(tok.children or [])

    walk(_MD.parse(text, env))
    return sorted(found | {ref["href"] for ref in env.get("references", {}).values()})
