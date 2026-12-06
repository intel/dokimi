# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The documents of tests/test_markdown_reference.py (#1672): Markdown blocks of every kind, in every container.

The texts are ours. Each leaf block goes into six containers and three indentations, and the
representative blocks are paired in every order, with and without a blank line between. An id
carries no sequence number, so a block added later moves no id: `quote:fence3`,
`indent2:setext1`, `pair:para+atx2:blank`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

LEAVES: dict[str, list[str]] = {
    "para": ["alpha beta"],
    "para_two_lines": ["alpha beta", "gamma delta"],
    "atx1": ["# Alpha beta"],
    "atx2": ["## Alpha beta"],
    "atx3": ["### Alpha beta"],
    "atx6": ["###### Alpha beta"],
    "atx_closed": ["## Alpha beta ##"],
    "atx_no_space": ["##Alpha beta"],
    "setext1": ["Alpha beta", "==="],
    "setext2": ["Alpha beta", "---"],
    "setext1_one_char": ["Alpha beta", "="],
    "setext2_two_lines": ["Alpha beta", "gamma delta", "-------"],
    "thematic_stars": ["***"],
    "thematic_dashes": ["---"],
    "thematic_underscores": ["___"],
    "indented": ["    code one", "    code two"],
    "indented_tab": ["\tcode one"],
    "indented_with_blank": ["    code one", "", "    code two"],
    "fence3": ["```", "code one", "code two", "```"],
    "fence3_info": ["```python", "x = 1", "```"],
    "fence4_holds_fence3": ["````", "code one", "```", "code two", "````"],
    "fence5": ["`````", "code one", "`````"],
    "fence_tilde": ["~~~", "code one", "~~~"],
    "fence_tilde_holds_backticks": ["~~~", "```", "code one", "~~~"],
    "fence_closed_by_longer": ["```", "code one", "`````"],
    "fence_unclosed": ["```", "code one", "code two"],
    "fence_empty": ["```", "```"],
    "fence_holds_heading": ["```", "# not a heading", "```"],
    "fence_holds_atx2": ["```", "## Alpha beta", "```"],
    "fence_holds_blank": ["```", "code one", "", "code two", "```"],
    "backticks_with_backtick_info": ["``` not a fence ``` text"],
    "html_comment": ["<!-- a comment -->"],
    "html_comment_lines": ["<!--", "comment line", "-->"],
    "html_comment_then_text": ["<!-- a comment --> trailing text"],
    "html_div": ["<div>", "inner text", "</div>"],
    "link_reference": ['[ref]: /url "title"'],
}
REPRESENTATIVE = ["para", "atx2", "setext1", "setext2", "thematic_stars", "indented", "fence3", "fence_tilde",
                  "html_comment_lines", "html_div", "link_reference"]
CONTAINERS = ["top", "quote", "bullet", "ordered", "bullet_after_paragraph", "quote_in_bullet"]
INDENTS = (1, 2, 3)


class Document(NamedTuple):
    id: str
    text: str


def _indented(prefix: str, lines: list[str]) -> list[str]:
    return [(prefix + ln) if ln else "" for ln in lines]


def _quote(lines: list[str]) -> list[str]:
    return [("> " + ln) if ln else ">" for ln in lines]


def _bullet(lines: list[str]) -> list[str]:
    return ["- " + lines[0]] + _indented("  ", lines[1:])


def _ordered(lines: list[str]) -> list[str]:
    return ["1. " + lines[0]] + _indented("   ", lines[1:])


def _after_paragraph(lines: list[str]) -> list[str]:
    return ["- item text", ""] + _indented("  ", lines)


def _quote_in_bullet(lines: list[str]) -> list[str]:
    return ["- > " + lines[0]] + [("  > " + ln) if ln else "  >" for ln in lines[1:]]


_WRAPPERS: dict[str, Callable[[list[str]], list[str]]] = {
    "top": list,
    "quote": _quote,
    "bullet": _bullet,
    "ordered": _ordered,
    "bullet_after_paragraph": _after_paragraph,
    "quote_in_bullet": _quote_in_bullet,
}


def in_container(container: str, lines: list[str]) -> list[str]:
    return _WRAPPERS[container](lines)


def _text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def documents() -> list[Document]:
    docs = [Document(f"{c}:{name}", _text(in_container(c, lines)))
            for name, lines in LEAVES.items() for c in CONTAINERS]
    docs += [Document(f"indent{n}:{name}", _text(_indented(" " * n, lines)))
             for name, lines in LEAVES.items() for n in INDENTS]
    for first in REPRESENTATIVE:
        for second in REPRESENTATIVE:
            for blank in (True, False):
                joined = LEAVES[first] + ([""] if blank else []) + LEAVES[second]
                docs.append(Document(f"pair:{first}+{second}:{'blank' if blank else 'adjacent'}", _text(joined)))
    return docs
