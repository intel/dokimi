# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The documents of tests/test_markdown_reference.py (#1672): Markdown blocks of every kind, in every container.

The texts are ours. Each leaf block goes into six containers and three indentations, and the
representative blocks are paired in every order, with and without a blank line between. A white
space axis follows: the white space before a block and around a quote marker is respelled (a tab, a
no-break space, four to five spaces), and the closing line of a fence alone. An id carries no
sequence number, so a block added later moves no id, and its first part names the family:
`quote:fence3`, `indent2:setext1`, `pair:para+atx2:blank`, `wsquote:tab:fence3`.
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

# The white space axis: the spellings of the white space before a block and around a quote marker.
NBSP = "\u00a0"
FENCES = ["fence3", "fence_tilde"]
TOP_PREFIXES = {"space4": "    ", "tab": "\t", "space1_tab": " \t", "space3_tab": "   \t", "nbsp": NBSP}
QUOTE_MARKERS = {
    "nospace": ">", "space2": ">  ", "space4": ">    ", "space5": ">     ", "tab": ">\t", "space_tab": "> \t",
    "space3_tab": ">   \t", "space4_tab": ">    \t", "space_nbsp": "> " + NBSP, "before_space1": " > ",
    "before_space3": "   > ", "before_space4": "    > ", "before_tab": "\t> ",
}
NESTED_MARKERS = {"spaced": "> > ", "nospace": ">>", "tab_between": "> \t> ", "space3_between": ">   > ",
                  "space4_between": ">    > "}
ITEM_HEADS = {"after_text": ["- item text"], "after_blank": ["- item text", ""]}
# The closing line of a fence alone is respelled: (before the run, after it).
CLOSERS = {"space4": ("    ", ""), "tab": ("\t", ""), "space2_tab": ("  \t", ""), "nbsp_after": ("", NBSP)}
CLOSER_BASES = {"top": "", "quote": "> ", "nested": "> > "}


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


def _prefixed(prefix: str, lines: list[str]) -> list[str]:
    """Each line gets the prefix; a blank line gets it with its trailing spaces and tabs cut."""
    return [(prefix + ln) if ln else prefix.rstrip(" \t") for ln in lines]


def _spelled_prefixes(family: str, prefixes: dict[str, str], names: list[str]) -> list[Document]:
    return [Document(f"{family}:{spelling}:{name}", _text(_prefixed(prefix, LEAVES[name])))
            for name in names for spelling, prefix in prefixes.items()]


def _quote_under_item(name: str) -> list[Document]:
    docs = []
    for variant, head in ITEM_HEADS.items():
        body = head + _prefixed("  > ", LEAVES[name])
        docs.append(Document(f"wsitem:{variant}:{name}", _text(body)))
        docs.append(Document(f"wsitem:{variant}_then_outer:{name}", _text(body + ["> outer text"])))
    return docs


def _closing_line_respelled(name: str) -> list[Document]:
    lines = LEAVES[name]
    docs = []
    for where, base in CLOSER_BASES.items():
        for spelling, (before, after) in CLOSERS.items():
            body = _prefixed(base, lines[:-1]) + [base + before + lines[-1] + after] + _prefixed(base, ["after text"])
            docs.append(Document(f"wsclose:{where}_{spelling}:{name}", _text(body)))
    return docs


def _tab_between_markers_on_the_second_line(name: str) -> Document:
    lines = LEAVES[name]
    body = ["> > " + lines[0], "> \t> " + lines[1]] + _prefixed("> > ", lines[2:] + ["after text"])
    return Document(f"wsnested:tab_second_line:{name}", _text(body))


def white_space_documents() -> list[Document]:
    """The white space axis (#1672): the same blocks with the white space before them and around a quote marker respelled."""
    docs = _spelled_prefixes("wsindent", TOP_PREFIXES, REPRESENTATIVE)
    docs += _spelled_prefixes("wsquote", QUOTE_MARKERS, FENCES)
    docs += _spelled_prefixes("wsnested", NESTED_MARKERS, FENCES)
    docs += [_tab_between_markers_on_the_second_line(name) for name in FENCES]
    for name in FENCES:
        docs += _quote_under_item(name)
    for name in FENCES:
        docs += _closing_line_respelled(name)
    return docs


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
    return docs + white_space_documents()
