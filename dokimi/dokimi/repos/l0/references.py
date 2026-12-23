# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Claims of the reference links of a guidance file: ``[text][label]`` and ``[label][]`` against the labels the file defines.

The definitions and the uses are read as CommonMark reads them, by markdown-it-py: its block pass takes the definitions
(also in a quote or a list item, a label or a destination over two lines), and its inline pass skips code spans, autolinks,
raw HTML, escapes and the target of an inline link, so none of those holds a use.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from markdown_it import MarkdownIt
from markdown_it.common.utils import normalizeReference
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.link import link as _link

from dokimi import markdown_blocks

from .markdown import _LINK_RE, _SPAN_RE

if TYPE_CHECKING:
    from .core import Scan

_LABEL_MAX = 999  # CommonMark: a label has at most 999 characters
_ESCAPE = re.compile(r"\\.", re.S)
_LINE_BREAK = re.compile(r"\s*\n\s*")
_PARSER = MarkdownIt("commonmark", {"inline_definitions": True}).disable(["inline"])


@dataclass
class References:
    labels: dict[str, str] = field(default_factory=dict)  # normalized definition label -> its first spelling
    uses: list[tuple[int, str, str, str]] = field(default_factory=list)  # (line, label as written, reference as written, line text)
    literal: list[tuple[int, str]] = field(default_factory=list)  # (line, target) of the parentheses text after a defined reference


def _image_opener(src: str, start: int) -> bool:
    """Whether the ``[`` at ``start`` follows an ``!`` that is not itself escaped by an odd run of backslashes."""
    if src[start - 1:start] != "!":
        return False  # mutation-ok[return-none]: the caller tests the result for truth, so None reads as False
    end = start - 1
    begin = end
    while begin > 0 and src[begin - 1] == "\\":
        begin -= 1
    return (end - begin) % 2 == 0


def _link_at(state: StateInline, at: int) -> bool:
    """Whether markdown-it's link rule reads a link that starts at ``at``; the position of the state stays."""
    kept = state.pos
    state.pos = at
    found = _link(state, True)  # mutation-ok[flip-bool]: a non-silent probe only pushes tokens that `read_references` discards, and a nested reference it records is skipped when the real parse meets its label span, so uses are the same
    state.pos = kept
    return found


def _note_literal(state: StateInline, label_end: int) -> None:
    """Record the target of the parentheses after a defined reference, which are text; spans are cut out as `split` cuts them, to match its link."""
    src = state.src
    literal = _LINK_RE.match(_SPAN_RE.sub("", src[label_end:]))
    if literal is not None and "\n" not in literal.group(0):  # `split` reads a link on one physical line, so a target over two lines is no entry of its links
        # mutation-ok[bump-int]: the content of a paragraph or heading starts with no line end
        line_of_bracket = state.env["dokimi_line"] + src.count("\n", 0, label_end)
        state.env["dokimi_literal"].append((line_of_bracket, literal.group(1)))


def _reference(state: StateInline) -> tuple[int, str, str] | None:
    """The full or collapsed reference that starts at the position, as (line, label, reference as written), else None.

    A shortcut ``[label]``, an image, a footnote (also as the label), a link ``[text][a](b)`` whose ``a`` is not defined and ``[a](b)`` parses as an inline link, and a label with a bracket in it are no use.
    """
    src, start = state.src, state.pos
    if src[start] != "[" or src[start + 1:start + 2] == "^" or _image_opener(src, start):
        return None
    if src is not state.env["dokimi_content"]:  # the alt text of an image is read on its own, apart from the line count
        return None
    if any(first <= start <= last for first, last in state.env["dokimi_label_spans"]):  # the label of a reference recorded in this block
        return None
    text_end = state.md.helpers.parseLinkLabel(state, start, True)
    if text_end < 0 or src[text_end + 1:text_end + 2] != "[":
        return None
    label_end = state.md.helpers.parseLinkLabel(state, text_end + 1)
    if label_end < 0:
        return None
    label, text = src[text_end + 2:label_end], src[start + 1:text_end]
    label = label or text
    if label.startswith("^") or "[" in _ESCAPE.sub("", label) or not normalizeReference(label):
        return None
    if src[label_end + 1:label_end + 2] == "(":
        if normalizeReference(label) in state.env.get("references", {}):
            _note_literal(state, label_end)
        elif _link_at(state, text_end + 1):
            return None  # an undefined label before "(" that parses as an inline link is the text of that link
    # mutation-ok[bump-int]: the content of a paragraph or heading starts with no line end
    line = state.env["dokimi_line"] + src.count("\n", 0, start)
    # mutation-ok[swap-addsub]: a later `[` cannot start at text_end - 1: the `]` at text_end would close its text, leaving no `[` of this label
    state.env["dokimi_label_spans"].append((text_end + 1, label_end))
    return line, _LINE_BREAK.sub(" ", label), _LINE_BREAK.sub(" ", src[start:label_end + 1])


def _use(state: StateInline, silent: bool) -> bool:
    """Record the reference that starts at the position, and consume nothing: the link rule goes on from there."""
    found = None if silent else _reference(state)
    if found is not None:
        state.env["dokimi_uses"].append(found)
    return False  # mutation-ok[return-none]: the tokenizer tests the result for truth, so None moves on as False does


_PARSER.inline.ruler.before("link", "dokimi_reference", _use)


def read_references(text: str) -> References:
    """The labels ``text`` defines and the full and collapsed references it uses outside code."""
    env: dict[str, Any] = {"dokimi_uses": [], "dokimi_literal": []}
    tokens = _PARSER.parse(text, env)
    found = References()
    for tok in tokens:
        if tok.type == "definition" and len(tok.meta["label"]) <= _LABEL_MAX:
            found.labels.setdefault(tok.meta["id"], tok.meta["label"].strip())
    lines = markdown_blocks.lines(text)
    for tok in tokens:
        # mutation-ok[drop-clause]: every inline token of the block pass has a line range; the test is for the type checker
        if tok.type == "inline" and tok.map is not None:
            env["dokimi_content"], env["dokimi_line"] = tok.content, tok.map[0] + 1
            env["dokimi_label_spans"] = []
            _PARSER.inline.parse(tok.content, _PARSER, env, [])
    found.literal = env["dokimi_literal"]
    found.uses = [(n, label, written, lines[n - 1]) for n, label, written in env["dokimi_uses"]]
    return found


def links_outside_text(links: list[tuple[int, str, str]], literal: list[tuple[int, str]]) -> list[tuple[int, str, str]]:
    """``links`` without the targets of the parentheses that are text (``found.literal``): one entry each, and the links inside that text stay."""
    left = Counter(literal)
    kept: list[tuple[int, str, str]] = []

    def keep(n: int, target: str, ctx: str) -> None:
        if left[n, target] > 0:  # the target is text: only the links inside it stay, each under the same rule
            left[n, target] -= 1
            for inner in _LINK_RE.findall(target):
                keep(n, inner, ctx)
        else:
            kept.append((n, target, ctx))

    for n, target, ctx in links:
        keep(n, target, ctx)
    return kept


def check_references(scan: Scan, file: str, found: References) -> None:
    """One ``link`` claim per full or collapsed reference: ``ok`` when the file defines its label, else ``unresolved``.

    One file does not show whether the author meant a reference (``[UI][console]``, ``weights[i][j]``), so a missing definition is never ``fail`` (contract §8: only ``fail`` counts against the guidance, ``unresolved`` needs a human look).
    """
    for n, label, written, ctx in found.uses:
        if normalizeReference(label) in found.labels:
            scan.add(file, n, "link", written, "ok", f"[{label}] is defined in {file}", ctx)
        else:
            scan.add(file, n, "link", written, "unresolved", f"no reference definition [{label}] in {file}", ctx)


def reference_hint(labels: dict[str, str], target: str) -> str:
    """The end of the reason of an inline link whose target is a label the file defines: it was likely a reference."""
    spelled = labels.get(normalizeReference(target))
    if spelled is None:
        return ""
    return f"; [{spelled}] is a reference definition of this file: [{spelled}][{spelled}]?"
