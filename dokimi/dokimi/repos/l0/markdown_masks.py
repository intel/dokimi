# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A guidance file with what CommonMark reads as code, an autolink or raw HTML blanked, for :func:`~dokimi.repos.l0.markdown.split` to read no link and no path in it.

markdown-it-py reads the file: the lines of an indented code block, and a code span that the single-backtick pattern of
``split`` does not read (two or more backticks, a backtick inside, a line end inside), are blanked (#2245), and so are
an autolink, inline raw HTML (a tag with its attributes, a comment) and the lines of an HTML block (#2246). A code span
of one backtick stays, for ``split`` to read as a span. Every line end stays where it is, so ``split`` reads the same lines.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.autolink import autolink
from markdown_it.rules_inline.backticks import backtick
from markdown_it.rules_inline.html_inline import html_inline
from markdown_it.rules_inline.image import image
from markdown_it.token import Token

from dokimi import markdown_blocks

# mutation-ok[drop-element]: with the inline rule off, text_join has no inline children to join: the tokens are the same
_PARSER = MarkdownIt("commonmark").disable(["inline", "text_join"])
_LINE_END = re.compile(r"\r\n|\r|\n")
# A blanked piece reads "(<(<...": a bare link target stops at "(<(", an angle-bracket one at "<", and no span holds it.
_BLANK = "(<"
_KEEP = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")  # every line end `str.splitlines` cuts at stays

Rule = Callable[[StateInline, bool], bool]
Blanks = Callable[[list[Token], str], bool]


def _code(pushed: list[Token], read: str) -> bool:
    """Whether the backtick rule read a code span (``read`` its source) that ``split``'s single-backtick pattern does not."""
    code = next((t for t in pushed if t.type == "code_inline"), None)
    return code is not None and (code.markup != "`" or "`" in code.content or "\n" in read)


def _recorded(rule: Rule, blanks: Blanks) -> Rule:
    """``rule``, recording the source range of what it read, in the inline token's content, when ``blanks`` says that piece is blanked.

    A rule that reads nothing, or runs silent, pushes no token, so ``blanks`` sees none. The alt text of an image is parsed
    as a string of its own (``state.src`` is not the token's content): its range is moved by the alt text's place (:func:`_image`)."""
    def run(state: StateInline, silent: bool) -> bool:
        start, count = state.pos, len(state.tokens)
        found = rule(state, silent)
        if blanks(state.tokens[count:], state.src[start:state.pos]):
            base = _base(state)
            state.env["dokimi_blanks"].append((base + start, base + state.pos))
        return found
    return run


def _base(state: StateInline) -> int:
    """Where ``state.src`` starts in the inline token's content: 0 for that content, else it is the alt text an image rule
    parses, at the place :func:`_image` keeps."""
    return 0 if state.src is state.env["dokimi_content"] else state.env["dokimi_alts"][-1]


def _image(state: StateInline, silent: bool) -> bool:
    """The image rule, with the place of its alt text (after ``![``) in the inline token's content kept while it parses it."""
    alts = state.env["dokimi_alts"]
    alts.append(_base(state) + state.pos + 2)
    try:
        return image(state, silent)
    finally:
        alts.pop()


def _read(pushed: list[Token], read: str) -> bool:
    """An autolink or raw HTML the rule read is blanked whole: its text is a URI or a tag, never a Markdown link."""
    return bool(pushed)


_PARSER.inline.ruler.at("backticks", _recorded(backtick, _code))
_PARSER.inline.ruler.at("autolink", _recorded(autolink, _read))
_PARSER.inline.ruler.at("html_inline", _recorded(html_inline, _read))
_PARSER.inline.ruler.at("image", _image)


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


def _blank(chars: list[str], offsets: Iterable[int]) -> None:
    for k, i in enumerate(offsets):
        if chars[i] not in _KEEP:
            chars[i] = _BLANK[k % 2]


def blanked(shown: str) -> bool:
    """Whether a line of :func:`masked` text is blanked whole, as a line of indented code or of an HTML block is (a line
    that holds only blanking characters or nothing reads so too: it holds no code fence either)."""
    return not shown.strip(_BLANK)


def masked(text: str) -> str:
    """``text`` with the code ``split`` must not read blanked, of the same length and with the same line ends."""
    lines = markdown_blocks.lines(text)
    starts = [0, *(m.end() for m in _LINE_END.finditer(text))]
    chars = list(text)
    env: dict[str, Any] = {}
    for tok in _PARSER.parse(text, env):
        if tok.map is None:
            continue  # mutation-ok[delete-statement]: every token blanked below has a map; this only keeps the type checker sure
        if tok.type in ("code_block", "html_block"):
            for k in range(*tok.map):
                _blank(chars, range(starts[k], starts[k] + len(lines[k])))
        elif tok.type == "inline":
            env["dokimi_content"], env["dokimi_blanks"], env["dokimi_alts"] = tok.content, [], []
            _PARSER.inline.parse(tok.content, _PARSER, env, [])
            at = _offsets(tok.content, tok.map[0], lines, starts)
            for start, end in env["dokimi_blanks"]:
                _blank(chars, [i for i in at[start:end] if i is not None])
    return "".join(chars)
