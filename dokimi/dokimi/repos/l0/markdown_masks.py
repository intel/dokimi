# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A guidance file with what CommonMark reads as code, an autolink or raw HTML blanked, for :func:`~dokimi.repos.l0.markdown.split` to read no link and no path in it.

markdown-it-py reads the file: the lines of an indented code block, and a code span that the single-backtick pattern of
``split`` does not read (two or more backticks, a backtick inside, a line end inside), are blanked (#2245), and so are
an autolink, inline raw HTML (a tag with its attributes, a comment) and the lines of an HTML block (#2246). A code span
of one backtick stays, for ``split`` to read as a span. Every line end stays where it is, so ``split`` reads the same lines.
:func:`shown` also blanks what a reader never sees of a link, for the words of a dependency (#2089).
:func:`without_code_and_html` is for a reader with link and code-span patterns of its own (#2323).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from itertools import pairwise
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.autolink import autolink
from markdown_it.rules_inline.backticks import backtick
from markdown_it.rules_inline.html_inline import html_inline
from markdown_it.rules_inline.link import link
from markdown_it.token import Token

from dokimi import markdown_blocks

# mutation-ok[drop-element]: with the inline rule off, text_join has no inline children to join: the tokens are the same
_PARSER = MarkdownIt("commonmark", {"maxNesting": markdown_blocks.NESTING}).disable(["inline", "text_join"])
_LINE_END = re.compile(r"\r\n|\r|\n")
# A blanked piece reads "(<(<...": a bare link target stops at "(<(", an angle-bracket one at "<", and no span holds it.
_BLANK = "(<"
# For a reader whose link pattern takes spaces around a destination: with "<" first, `[a]<b>` does not become `[a](`.
_NO_LINK = "<("
_KEEP = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")  # every line end `str.splitlines` cuts at stays

Rule = Callable[[StateInline, bool], bool]
Blanks = Callable[[list[Token], str], bool]


def _code(pushed: list[Token], read: str) -> bool:
    """Whether the backtick rule read a code span (``read`` its source) that ``split``'s single-backtick pattern does not."""
    code = next((t for t in pushed if t.type == "code_inline"), None)
    return code is not None and (code.markup != "`" or "`" in code.content or "\n" in read)


def _recorded(rule: Rule, blanks: Blanks) -> Rule:
    """``rule``, recording the source range of what it read, in the inline token's content, when ``blanks`` says that piece is blanked.

    A rule that reads nothing, or runs silent, pushes no token, so ``blanks`` sees none."""
    def run(state: StateInline, silent: bool) -> bool:
        start, count = state.pos, len(state.tokens)
        found = rule(state, silent)
        for token in state.tokens[count:]:
            token.meta["at"] = start
        if blanks(state.tokens[count:], state.src[start:state.pos]):
            state.env["dokimi_blanks"].append((start, state.pos))
        return found
    return run


def _read(pushed: list[Token], read: str) -> bool:
    """An autolink or raw HTML the rule read is blanked whole: its text is a URI or a tag, never a Markdown link."""
    return bool(pushed)


def _hidden(state: StateInline, silent: bool) -> bool:
    """The link rule, recording the title of an inline link and the label of a reference one, which may run over lines."""
    start = state.pos
    found = link(state, silent)
    if found and not silent:
        at, end = state.md.helpers.parseLinkLabel(state, start, True) + 1, state.pos
        if state.src[at:at + 1] == "(":
            to = len(state.src) - len(state.src[at + 1:].lstrip(" \t\n"))
            found_at = state.md.helpers.parseLinkDestination(state.src, to, end)
            at, end = found_at.pos if found_at.ok else to, end - 1  # none read, as in `[a]()`: its `pos` is 0
        state.env["dokimi_hidden"].append((at, end))
    return found


_PARSER.inline.ruler.at("link", _hidden)
_PARSER.inline.ruler.at("backticks", _recorded(backtick, _code))
_PARSER.inline.ruler.at("autolink", _recorded(autolink, _read))
_PARSER.inline.ruler.at("html_inline", _recorded(html_inline, _read))
# The image rule parses its alt text as a string of its own, whose offsets are not the token's content's. Off, the link
# rule reads the label in place, so the same code is blanked at the same places (an image reads as "!" and a link).
_PARSER.inline.ruler.disable("image")


def _offsets(content: str, first: int, lines: list[str], starts: list[int]) -> list[int | None]:
    """The offset in the file of each character of an inline token's ``content`` (None for its line ends and indentation).

    Each line of the content is the end of a line of the file from ``first`` on, without its container marks and its
    indentation (an ATX heading also without its closing ``#``), so it is found as the last place that line holds it.
    """
    found: list[int | None] = []
    for k, piece in enumerate(content.split("\n")):
        line = lines[first + k].replace("\0", "\ufffd")  # markdown-it reads a NUL as U+FFFD
        core = piece.strip(" \t")
        lead = len(piece) - len(piece.lstrip(" \t"))
        col = line.rfind(core)
        # mutation-ok[drop-clause,take-branch]: a guard for a line markdown-it rewrote otherwise; with the NUL undone, each one holds its piece, and its blanks map onto the line's own
        found.extend(starts[first + k] + col - lead + i if col >= 0 and lead <= i < lead + len(core) else None for i in range(len(piece)))
        found.append(None)  # the line end
    return found


def _blank(chars: list[str], offsets: Iterable[int], fill: str = _BLANK) -> None:
    for k, i in enumerate(offsets):
        if chars[i] not in _KEEP:
            chars[i] = fill[k % len(fill)]


def _blank_lines(chars: list[str], span: list[int], lines: list[str], starts: list[int], fill: str = _BLANK) -> None:
    for k in range(*span):
        _blank(chars, range(starts[k], starts[k] + len(lines[k])), fill)


def _no_spans(ranges: list[tuple[int, int]], content: str) -> list[tuple[int, int]]:
    """The recorded ``ranges`` of ``content`` that are no code span: only a span starts with a backtick."""
    return [(start, end) for start, end in ranges if content[start] != "`"]


def without_code_and_html(text: str) -> str:
    """``text`` with the lines of an indented code block and of an HTML block as spaces, so that the paragraph above ends
    there, and each autolink and inline raw HTML blanked so that no link is read in or through it. Code spans stay."""
    return _parsed(text, hide=False, spans=True)[0]


def masked(text: str) -> str:
    """``text`` with the code ``split`` must not read blanked, of the same length and with the same line ends."""
    return read(text)[0]


def blanked(shown: str) -> bool:
    """Whether a line of :func:`masked` text is blanked whole, as a line of indented code or of an HTML block is (a line
    that holds only blanking characters or nothing reads so too: it holds no code fence either)."""
    return not shown.strip(_BLANK)


def shown(text: str) -> str:
    """:func:`masked` text with link titles, the labels of reference links and link reference definitions as spaces."""
    return _parsed(text, hide=True)[0]


def bold_code(text: str) -> frozenset[int]:
    """The offsets in ``text``, one paragraph's, of each code span that is alone in strong emphasis as CommonMark reads it,
    or with only a ``:`` or ``.`` after it there."""
    env: dict[str, Any] = {"dokimi_blanks": [], "dokimi_hidden": []}
    tokens = _PARSER.inline.parse(text, _PARSER, env, [])
    out: set[int] = set()
    for i, (before, code) in enumerate(pairwise(tokens), 1):
        if before.type == "strong_open" and code.type == "code_inline":
            end = i + 1 + (tokens[i + 1].content in (":", "."))
            if tokens[end].type == "strong_close":
                out.add(code.meta["at"])
    return frozenset(out)


def read(text: str) -> tuple[str, dict[int, int], frozenset[int], frozenset[int]]:
    """:func:`masked` text, the 0-based lines that markdown-it reads as paragraph or heading text, each with the first line
    of its paragraph or heading (a ``` four columns in after a paragraph line is one of them, and opens no fence), those of
    them where a paragraph starts, and those where no list item opens (a marker there is text)."""
    return _parsed(text, hide=False)


def _parsed(text: str, *, hide: bool, spans: bool = False) -> tuple[str, dict[int, int], frozenset[int], frozenset[int]]:
    block, inline = (" ", _NO_LINK) if spans else (_BLANK, _BLANK)
    lines = markdown_blocks.lines(text)
    starts = [0, *(m.end() for m in _LINE_END.finditer(text))]
    chars = list(text)
    env: dict[str, Any] = {}
    prose: dict[int, int] = {}
    heads: set[int] = set()
    tokens = _PARSER.parse(text, env)
    for tok in tokens:
        if tok.map is None:
            continue  # mutation-ok[delete-statement]: every token blanked below has a map; this only keeps the type checker sure
        if tok.type in ("code_block", "html_block"):
            _blank_lines(chars, tok.map, lines, starts, block)
        elif tok.type == "paragraph_open":
            heads.add(tok.map[0])
        elif tok.type == "inline":
            prose.update(dict.fromkeys(range(*tok.map), tok.map[0]))
            env["dokimi_blanks"], env["dokimi_hidden"] = [], []
            _PARSER.inline.parse(tok.content, _PARSER, env, [])
            at = _offsets(tok.content, tok.map[0], lines, starts)
            for start, end in _no_spans(env["dokimi_blanks"], tok.content) if spans else env["dokimi_blanks"]:
                _blank(chars, [i for i in at[start:end] if i is not None], inline)
            for start, end in env["dokimi_hidden"] if hide else ():
                _blank(chars, [i for i in at[start:end] if i is not None], " ")
    for ref in [*env.get("references", {}).values(), *env.get("duplicate_refs", ())] if hide else ():
        _blank_lines(chars, ref["map"], lines, starts, " ")
    items = {tok.map[0] for tok in tokens if tok.map and tok.type == "list_item_open"}
    return "".join(chars), prose, frozenset(heads), frozenset(prose.keys() - items)
