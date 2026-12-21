# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Split a guidance file into the pieces L0 checks: links, inline code spans, fenced code.

Only structure is recognised here; what a piece claims is decided by the
checks. Line numbers are 1-based, as in an editor.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from dokimi.quote_marks import code_indented, strip_quote_marks

SHELL_LANGS = frozenset({"", "bash", "sh", "shell", "console", "zsh"})  # not `text`: that is output
STARLARK_LANGS = frozenset({"starlark", "bzl", "bazel", "build"})
# Starlark is a Python dialect, so a BUILD snippet is often fenced as Python; such a fence is checked when it reads
# like BUILD code (see ``adapters.reads_as_build``).
PYTHON_LANGS = frozenset({"python", "py", "python3"})

# A target may hold balanced parentheses, as in `a_(b).md`, or be `<in angle brackets>` with spaces;
# a title is "double", 'single' or (parenthesised).
_TITLE = r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?"""
_LINK_RE = re.compile(rf"\]\(\s*(<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))+){_TITLE}\s*\)")
# A reference definition, `[label]: target "title"`, on a line of its own. Not a footnote (`[^1]: text`).
_REFDEF_RE = re.compile(rf"^ {{0,3}}\[(?!\^)[^\]]+\]:\s*(<[^<>\n]*>|\S+){_TITLE}\s*$")
# The start of a definition, also in a block quote or a list item: its label up to the `]:`, or to the end of the line
# when the label goes on (CommonMark lets a label span lines). The target follows on the line or the next one.
_LABEL_RE = re.compile(r"^[ >]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*\[(?!\^)(?P<label>(?:[^\[\]\\]|\\.)*)(?P<end>\]:)?")
_LABEL_MORE_RE = re.compile(r"(?P<more>(?:[^\[\]\\]|\\.)*)(?P<end>\]:)?")  # a line that goes on with the label
_LABEL_MAX = 999  # CommonMark: a label has at most 999 characters
# A full reference `[text][label]` or a collapsed one `[label][]`; an image `![text][label]` is matched to be skipped.
# Not a footnote, or a link `[text][a](b)`.
_REF_RE = re.compile(r"(?<!\\)(?P<image>!)?\[(?!\^)(?P<text>(?:[^\[\]\\]|\\.)*)\]\[(?P<label>(?:[^\[\]\\]|\\.)*)\](?!\()")
_SPAN_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_PATH_NOTATION = re.compile(
    r"\b(?:for example|for instance|e\.g\.)[:,]?[ \t]+[^`.;\n]{0,100}"
    r"`(?P<path>[^`\s]+/[^`\s]+)`[ \t]+(?:would|could) be (?:referenced|written|expressed) as "
    r"`(?:(?!://)[^`\s])+/(?-i:(?P=path))`", re.I,  # a directory prefix: a URL (``https://host/``) is not one
)
_FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*([\w+-]*)")
_ITEM_RE = re.compile(r"^( *)([-*+]|\d{1,9}[.)])([ \t]+)\S")


@dataclass
class Fence:
    line: int  # line of the opening fence
    lang: str
    lines: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Pieces:
    links: list[tuple[int, str, str]] = field(default_factory=list)  # (line, target, line text)
    spans: list[tuple[int, str, str]] = field(default_factory=list)  # (line, span, line text)
    # the spans of a path-notation example: no path claim, but still a workflow a version claim on the line names
    notation: list[tuple[int, str, str]] = field(default_factory=list)
    fences: list[Fence] = field(default_factory=list)
    parents: dict[int, list[int]] = field(default_factory=dict)  # list item line -> lines of the items it is nested in, nearest first
    item_of: dict[int, int] = field(default_factory=dict)  # continuation line of a list item -> line of its item (its parents are the item's)
    items: set[int] = field(default_factory=set)  # the lines that open a list item, nested or not
    labels: dict[str, str] = field(default_factory=dict)  # normalized definition label -> its first spelling; not a link target
    refs: list[tuple[int, str, str, str]] = field(default_factory=list)  # (line, label as written, reference as written, line text)


def normalize_label(label: str) -> str:
    """A label as CommonMark compares it: case folded, inner white space collapsed, ends stripped."""
    return " ".join(label.split()).casefold()


def _nest(stack: list[tuple[int, int]], line: str, n: int, pieces: Pieces) -> None:
    """Track the list items open at ``line`` (``stack`` holds ``(content column, line number)``) and record the parents of an item.

    An item is nested in the nearest open item whose content it starts at or past; one that starts before it is a sibling.
    An indented line that is no item closes the deeper items and continues the deepest one whose content it reaches (``item_of``).
    """
    text = line.expandtabs(4)
    item = _ITEM_RE.match(text)
    if item is None:
        if not line.strip():
            return
        if not line[:1].isspace():  # a paragraph or heading ends the list
            stack.clear()
            return
        _close_items(stack, line)
        owner = stack[-1][1] if stack else None
        if owner is not None:
            pieces.item_of[n] = owner
            if owner in pieces.parents:
                pieces.parents[n] = pieces.parents[owner]
        return
    pieces.items.add(n)
    indent = len(item.group(1))
    while stack and stack[-1][0] > indent:
        stack.pop()
    if stack:
        pieces.parents[n] = [ln for _, ln in reversed(stack)]
    gap = len(item.group(3))
    stack.append((indent + len(item.group(2)) + (gap if gap <= 4 else 1), n))


def _close_items(stack: list[tuple[int, int]], line: str) -> None:
    """An opening fence or an indented line closes the open items whose content it does not reach."""
    text = line.expandtabs(4)
    indent = len(text) - len(text.lstrip())
    while stack and stack[-1][0] > indent:
        stack.pop()


def _text(chunk: str) -> str:
    return chunk.splitlines()[0]


def _has_target(rest: str, chunks: list[str], after: int) -> bool:
    """A definition has a target: on its line after the ``:`` (``rest``), or else on the line ``after``."""
    if rest.strip():
        return True
    return after < len(chunks) and bool(_text(chunks[after]).lstrip(" >").strip())


def _defined_label(masked: str, line: str, chunks: list[str], i: int) -> str | None:
    """The label the definition that starts on ``chunks[i]`` defines, or None when the line starts none or it has no target.

    ``masked`` is ``line`` with its code spans blanked, the same length.
    """
    start = _LABEL_RE.match(masked)
    if start is None:
        return None
    label = line[start.start("label"):start.end("label")]
    if start.group("end"):
        return label if _has_target(masked[start.end():], chunks, i + 1) else None
    if start.end() != len(masked):
        return None
    for j in range(i + 1, len(chunks)):  # the label goes on: it ends on the line that has the `]:`
        text = _text(chunks[j]).lstrip(" >")
        if not text.strip():  # a blank line ends the paragraph
            return None
        more = _LABEL_MORE_RE.match(text)
        assert more is not None  # every part of the pattern may match nothing
        label += "\n" + more.group("more")
        if len(label) > _LABEL_MAX:
            return None
        if more.group("end"):
            return label if _has_target(text[more.end():], chunks, j + 1) else None
        if more.end() != len(text):
            return None
    return None


def _read_labels(out: Pieces, n: int, line: str, chunks: list[str], i: int) -> None:
    """A definition line defines its label; any other line holds the references that use one.

    A code span is blanked, not removed, so the brackets around it do not join; the destination of an inline link is blanked too.
    """
    masked = _SPAN_RE.sub(lambda m: "\0" * len(m.group()), line)
    defined = _defined_label(masked, line, chunks, i)
    if defined is not None and normalize_label(defined):
        out.labels.setdefault(normalize_label(defined), defined.strip())
        return
    masked = _LINK_RE.sub(lambda m: "](" + "_" * (len(m.group()) - 3) + ")", masked)
    for r in _REF_RE.finditer(masked):
        if r.group("image"):
            continue
        text, label = line[r.start("text"):r.end("text")], line[r.start("label"):r.end("label")]
        label = label if label.strip() else text
        if normalize_label(label):
            out.refs.append((n, label, line[r.start():r.end()], line))


def split(text: str) -> Pieces:
    """Links and spans outside fences, and every fenced block with its language.

    A fence in a block quote is read too: its lines lose the quote's markers (a deeper ``>`` is content) and it
    ends with its quote, at the first line with fewer markers, which is then read as any other line.
    """
    out = Pieces()
    depth = 0  # mutation-ok[bump-int]: set at each line outside a fence, before any read
    fence: Fence | None = None
    marker = ""
    items: list[tuple[int, int]] = []
    next_line = 1
    chunks = text.splitlines(keepends=True)
    for i, chunk in enumerate(chunks):
        n = next_line
        next_line += chunk.endswith(("\r", "\n"))
        line = chunk.splitlines()[0]
        body = line
        if fence is not None:
            body, got = strip_quote_marks(line, depth)
            if got < depth:  # the quote ended, and the fence with it
                out.fences.append(fence)
                fence = None
        if fence is None:
            body, depth = strip_quote_marks(line)
        quoted_code = bool(depth) and code_indented(line, depth)  # four columns after the markers: indented code
        m = None if quoted_code else _FENCE_RE.match(body)
        # mutation-ok[bump-int]: a fence run is one repeated character, and the info word after it holds no backtick
        if m and m.group(1)[0] == "`" and "`" in body[m.end(1):]:
            m = None  # CommonMark: a backtick fence's info string has no backticks, so this is inline code
        if fence is None and m:
            marker = m.group(1)
            fence = Fence(n, m.group(2).lower())
            _close_items(items, line)
            continue
        if fence is not None:
            # mutation-ok[bump-int]: a fence run is one repeated character, so its first and second are the same
            if not quoted_code and body.strip().startswith(marker[0] * len(marker)) and not body.strip().strip(marker[0]):
                out.fences.append(fence)
                fence = None
            else:
                fence.lines.append((n, body))
            continue
        _nest(items, line, n, out)
        prose = _SPAN_RE.sub("", line)  # not in code
        ref = _REFDEF_RE.match(prose)
        out.links.extend((n, t, line) for t in ([ref.group(1)] if ref else _LINK_RE.findall(prose)))
        _read_labels(out, n, line, chunks, i)
        spans = _SPAN_RE.findall(_PATH_NOTATION.sub("", line))
        out.spans.extend((n, s.strip(), line) for s in spans if s.strip())
        out.notation.extend((n, s.strip(), line) for m in _PATH_NOTATION.finditer(line) for s in _SPAN_RE.findall(m.group()))
    if fence is not None:  # unterminated: still checked
        out.fences.append(fence)
    return out
