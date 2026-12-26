# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Markdown as CommonMark reads it, for the skill checks of :mod:`dokimi.external.validate`.

:func:`outside_fences` gives the lines of a body that are in no fenced code block, :func:`link_view` those lines
without the text CommonMark reads as other code or raw HTML, and :func:`link_pieces` the link destinations and code-span
texts of the lines it is given. The fenced code blocks are those of :func:`dokimi.markdown_blocks.read`, the rest is
:func:`dokimi.repos.l0.markdown_masks.without_code_and_html`; the blockquote markers, the paragraphs and the link-destination rules
(parentheses up to :data:`LINK_PAREN_DEPTH_MAX` deep, escapes, reference definitions) are read here.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from typing import Optional
from urllib.parse import unquote

from dokimi import markdown_blocks
from dokimi.code_spans import CodeSpan, iter_code_spans, replace_code_spans
from dokimi.markdown_escapes import decoded
from dokimi.repos.l0.markdown_masks import without_code_and_html


def code_spans(text: str) -> Iterator[CodeSpan]:
    """The code spans of ``text``, of any run length, across lines: a run after a backslash opens none (#1073).

    The text of a span is literal (a backslash escapes nothing in it), so no link is read inside one.
    Group 2 of a span is the text.
    """
    return iter_code_spans(text, not_after="\\")


# Brackets and the backslashes that may escape them, in order (_unlinked_brackets).
BRACKET_RE = re.compile(r"\\\\|\\[\[\]]|[\[\]]")

# An inline link target balanced in parentheses up to 32 deep (``a(b(c)).md``), in angle brackets (no line
# break inside), with an optional title; split() reads one level of parentheses only, so these are read here.
_TITLE = r"""(?:"(?:[^"\\]|\\[\s\S])*"|'(?:[^'\\]|\\[\s\S])*'|\((?:[^()\\]|\\[\s\S])*\))"""
_TARGET_TITLE = rf"(?:\s+{_TITLE})?"
_LINK_OPEN_RE = re.compile(r"\]\(\s*")
# RFC 3986 scheme, dots included; a dotted one with a line or symbol after it is a file (:func:`is_uri`).
_URI_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+\-.]*:")
# After a file, a line or a symbol (``run.py:42``, ``run.py:10-20``, ``run.py:main``): read as the file's name.
_FILE_SUFFIX_RE = re.compile(r"\d+(?:[-:]\d+)?|[A-Za-z_]\w*")
_REFERENCE_RE = re.compile(r"\]\[([^\[\]]+)\]")
# A reference definition at the start of a block: label (no unescaped bracket, 999 characters at most), destination,
# and a title from that line or the next; an unclosed title is no title, text after it no definition; a bare one has no "<" first.
_DEFINITION_RE = re.compile(
    r"""[ ]{0,3}\[(?!\^)([^\[\]]{1,999})\]:[ \t]*\n?[ \t]*(<[^<>\n]*>|[^\s<]\S*)"""
    rf"""(?:(?:[ \t]+|[ \t]*\n[ \t]*){_TITLE})?[ \t]*(?:\n|$)"""
)
# A thematic break line (``---``, ``* * *``, ``___``), with its line end.
_THEMATIC_BREAK_RE = re.compile(r" {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})(?:\n|$)")
# A shortcut or collapsed reference: a link only for the nesting check (_descriptive_labels).
_SHORT_REFERENCE_RE = re.compile(r"(?<!\])\[([^\[\]]+)\](?:\[\])?")
_FULL_REFERENCE_RE = re.compile(r"\[([^\[\]]+)\]")
_LINK_END_RE = re.compile(rf"{_TARGET_TITLE}\s*\)")
LINK_PAREN_DEPTH_MAX = 32
# A setext heading underline (``=====``, ``--``): the heading ends there, so a definition may follow it.
_SETEXT_UNDERLINE_RE = re.compile(r" {0,3}(?:=+|-+)[ \t]*(?:\n|$)")
# Blocks that end a paragraph: a list item and an ATX heading (see _paragraphs).
_LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_COMMENT_OPEN_RE = re.compile(r" {0,3}<!--")
QUOTE_MARK_RE = re.compile(r"[ \t]{0,3}>[ \t]?")


def outside_fences(body: str) -> list[str]:
    """The lines of ``body`` that are not inside a fenced code block, without their blockquote markers."""
    return [line for _, line in fenced_view(body)]


def fenced_view(body: str) -> list[tuple[int, str]]:
    """The lines :func:`outside_fences` keeps, each with its 0-based index in ``body.splitlines()`` (-1 for the
    blank line it puts where a block or a quote depth ends).

    The fenced code blocks are those of :func:`dokimi.markdown_blocks.read`, as CommonMark reads them: in a block
    quote or a list item too, a quote on the item's own line included, never inside an HTML block or an indented code block, a tab counting to
    the next multiple of four columns. Every line of a block, its opener and closer included, is dropped, and a
    blank line stands before the block and after a closed one. A line ``splitlines`` cuts in pieces (at a form feed
    or a line separator) is dropped piece by piece with its line. A change of quote depth is a blank line.
    """
    return _view(body, body)


def link_view(body: str) -> list[tuple[int, str]]:
    """:func:`fenced_view` for the link and path checks: indented code, an autolink, a tag, a comment and an HTML block
    hold no link and no path (#2323, #2290). The fences are those of ``body`` itself, since a blanked list marker would
    turn the fence under it into indented code."""
    return _view(body, without_code_and_html(body))


def _view(body: str, shown: str) -> list[tuple[int, str]]:
    """The lines of ``shown``, ``body`` with some text blanked, that are in no fenced code block of ``body``."""
    lines: list[tuple[int, str]] = []
    current: markdown_blocks.Fence | None = None
    last_depth = 0
    # mutation-ok[flip-bool]: ``shown`` keeps every line end of ``body``, so their lengths never differ
    for index, (piece, fence) in enumerate(zip(shown.splitlines(), _fence_of_pieces(body), strict=True)):
        if fence is not current:
            if current is not None and current.closed:
                lines.append((-1, ""))  # a blank line keeps a definition above the block from reaching below it
            if fence is not None:
                lines.append((-1, ""))
            current = fence
        if fence is not None:
            continue
        rest, count = _unquote(piece)
        if count != last_depth:
            lines.append((-1, ""))
        last_depth = count
        lines.append((index, rest))
    if current is not None and current.closed:
        lines.append((-1, ""))
    return lines


def _fence_of_pieces(body: str) -> list[markdown_blocks.Fence | None]:
    """The fenced block of :func:`dokimi.markdown_blocks.read` that holds each piece of ``body.splitlines()``, or
    None. The block reader ends a line at CR LF, CR or LF only, so a piece maps to the line it starts in."""
    fence_of = {k: fence for fence in markdown_blocks.read(body).fences for k in fence.lines}
    found: list[markdown_blocks.Fence | None] = []
    line = 0
    for piece in body.splitlines(keepends=True):
        found.append(fence_of.get(line))
        line += piece.endswith(("\n", "\r"))
    return found


def _unquote(line: str) -> tuple[str, int]:
    """``line`` without its blockquote markers, and how many it lost. A marker sits at most three columns in, a tab
    counting to the next multiple of four from its physical column, so a tab before ``>`` makes no marker
    (CommonMark reads indented code) but one after an outer marker may."""
    count = 0
    pos = col = start = 0  # the next character, its physical column, and the column where the quote's content starts
    while True:
        end, at = pos, col
        while end < len(line) and line[end] in " \t":
            at += 4 - at % 4 if line[end] == "\t" else 1
            end += 1
        if end >= len(line) or line[end] != ">" or at - start > 3:
            return line[pos:], count
        pos, col = end + 1, at + 1
        start = col
        if pos < len(line) and line[pos] in " \t":
            start = col + 1  # the one column a marker takes after it; a tab's other columns stay as indentation
            col += 4 - col % 4 if line[pos] == "\t" else 1
            pos += 1
        count += 1  # mutation-ok[bump-int]: the callers only compare depths for equality, which a step of 2 keeps


def _comment_end(lines: list[str], index: int) -> int:
    """The index after the HTML comment block that opens at ``lines[index]``: after the line holding its ``-->``."""
    line = lines[index]
    if "-->" in line[line.find("<!--") + 4 :]:
        return index + 1
    return next((end + 1 for end in range(index + 1, len(lines)) if "-->" in lines[end]), len(lines))


def _ends_block(line: str, block: list[str]) -> bool:
    """Whether ``line`` ends the paragraph ``block`` before it: a blank line, a list item or an ATX heading. A lone
    ``-`` under prose is a setext underline, not an empty list item, which cannot interrupt a paragraph."""
    underline = bool(block) and not _LIST_ITEM_RE.match(block[0]) and _SETEXT_UNDERLINE_RE.match(line) is not None
    return not line.strip() or bool(_LIST_ITEM_RE.match(line) and not underline) or bool(_HEADING_RE.match(line))


def _closes_heading(block: list[str]) -> bool:
    """Whether the last line of ``block`` is a setext underline: the heading above ends there (CommonMark §4.3)."""
    return len(block) > 1 and not _LIST_ITEM_RE.match(block[0]) and _SETEXT_UNDERLINE_RE.match(block[-1]) is not None


def _paragraph_blocks(lines: list[str]) -> list[tuple[int, str]]:
    """The paragraphs of ``lines`` (blank lines end one), each joined by newlines, with the index in ``lines`` of its first line.

    A thematic break ends one and is no part of any. A list item, an ATX heading and an HTML comment block (up to the
    line that holds ``-->``) are blocks of their own: a code span cannot run across them (CommonMark).
    """
    out: list[tuple[int, str]] = []
    block: list[str] = []
    first = 0
    padded = lines + [""]
    index = 0
    while index < len(padded):
        line = padded[index]
        comment = _COMMENT_OPEN_RE.match(line) is not None
        if comment or _THEMATIC_BREAK_RE.match(line) or _ends_block(line, block):
            if block:  # a break or a comment ends the paragraph: no link or code span runs across it
                out.append((first, "\n".join(block)))
                block = []
        if comment:
            end = _comment_end(lines, index)  # an unclosed comment runs to the last line, not past it
            out.append((index, "\n".join(padded[index:end])))
            index = end
            continue
        if line.strip() and not _THEMATIC_BREAK_RE.match(line):
            if not block:
                first = index
            block.append(line)
            if _HEADING_RE.match(line) or _closes_heading(block):  # a heading ends at its line or its underline
                out.append((first, "\n".join(block)))
                block = []
        index += 1
    return out


def _paragraphs(lines: list[str]) -> list[str]:
    """The paragraphs of ``lines`` (see :func:`_paragraph_blocks`)."""
    return [paragraph for _, paragraph in _paragraph_blocks(lines)]


# What an escaped bracket is masked to: two characters that are no bracket and no space, so that a label
# ``g\\]`` stays unlike ``g`` (:func:`_unmask_brackets` gives the backslash form back).
_ESCAPED_BRACKET = {"[": "\ue000\ue001", "]": "\ue000\ue002"}
_UNMASK_BRACKET = {v: "\\" + k for k, v in _ESCAPED_BRACKET.items()}
_MASKED_BRACKET_RE = re.compile("\ue000[\ue001\ue002]")


def _unmask_brackets(text: str) -> str:
    """``text`` with the masked escaped brackets of :func:`_unlinked_brackets` written as they were."""
    return _MASKED_BRACKET_RE.sub(lambda m: _UNMASK_BRACKET[m.group()], text)


def _unlinked_brackets(text: str) -> str:
    """``text`` with the brackets that open no link masked: an escaped one (``\\[``, two marker characters, so a
    label ``g\\]`` is not ``g``), and a ``]`` with no
    unescaped ``[`` still open before it, so ``\\[guide](x.md)`` and ``note](x.md)`` read no link while
    ``[![CI](badge.svg)](x.md)`` and ``[see [docs]](x.md)`` keep both. An escaped backslash is kept, so a
    bracket after it still counts."""
    out: list[str] = []
    open_count, pos = 0, 0
    for m in BRACKET_RE.finditer(text):
        token = m.group()
        out.append(text[pos : m.start()])
        pos = m.end()
        if token == "\\\\":
            out.append(token)
        elif token[0] == "\\":
            out.append(_ESCAPED_BRACKET[token[1]])
        elif token == "[":
            open_count += 1
            out.append(token)
        elif open_count:
            open_count -= 1
            out.append(token)
        else:
            out.append(" ")
    out.append(text[pos:])
    return "".join(out)


def _destination_stop(line: str, start: int) -> Optional[int]:
    """Where the link destination that begins at ``start`` ends, or None if no destination is there."""
    if start < len(line) and line[start] == "<":
        end = line.find(">", start + 1)
        return None if end == -1 or any(c in line[start + 1 : end] for c in "<\n") else end + 1
    depth, stop = 0, start
    while stop < len(line):
        char = line[stop]
        if char == "\\":
            stop += 2
            continue
        if char.isspace() or (char == ")" and depth == 0):
            break
        if char == "(":
            depth += 1
            if depth > LINK_PAREN_DEPTH_MAX:
                return None  # cmark caps it too; unbounded, each ``](`` of a hostile body scans to its end
        elif char == ")":
            depth -= 1
        stop += 1
    if depth or (stop == start and not (stop < len(line) and line[stop] == ")")):
        return None
    return stop  # an empty destination (``[a]()``) is a link


def _inline_destinations(text: str) -> list[str]:
    """The destinations of the inline links in ``text``, as written (``<...>`` kept, a title left out).

    A ``](`` opens a destination that runs to its matching parenthesis (up to 32 deep), or to the ``>``
    of an angle-bracketed one. The destination may start or end on another line of the paragraph.
    """
    found: list[str] = []
    for opened in _LINK_OPEN_RE.finditer(text):
        start = opened.end()
        stop = _destination_stop(text, start)
        if stop is not None and stop > start and _LINK_END_RE.match(text, stop):
            found.append(_unmask_brackets(text[start:stop]))
    return found


def is_uri(text: str) -> bool:
    """Whether a link destination, already decoded (``<>`` off, escapes, ``#``, ``?`` and ``%`` read), is a URL or
    another URI (``https:``, ``mailto:``, ``tel:``, ``x:``), not a file. A dotted scheme with a line or symbol after
    it (``notes.md:42``, ``notes.md:main``) is a file."""
    if "://" in text:
        return True
    scheme = _URI_SCHEME_RE.match(text)
    return bool(scheme and not ("." in scheme.group() and _FILE_SUFFIX_RE.fullmatch(text[scheme.end() :])))


def _decoded_destination(raw: str) -> str:
    """The destination as a path or URI: its escapes and character references decoded as CommonMark decodes them, then its ``#``, ``?`` and ``%`` read."""
    text = raw.strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    text = decoded(text)  # as `repo scan` decodes a destination (#2278)
    # mutation-ok[bump-int]: only the piece before the first ``#`` or ``?`` is read
    return unquote(text.split("#", 1)[0].split("?", 1)[0].strip())


_SQUARE_RE = re.compile(r"[\[\]]")


def _bracket_pairs(masked: str) -> dict[int, int]:
    """``{index of "]": index of the "[" that opens it}`` for the brackets of ``masked``, matched in one pass."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for m in _SQUARE_RE.finditer(masked):  # the brackets only: a text with few of them costs no Python step per character
        i = m.start()
        if m.group() == "[":
            stack.append(i)
        elif stack:
            pairs[i] = stack.pop()
    return pairs


def _balanced(destination: str) -> bool:
    """Whether a bare definition destination has balanced, unescaped parentheses (``<...>`` is taken whole)."""
    if destination.startswith("<"):
        return True
    depth, i = 0, 0
    while i < len(destination):
        char = destination[i]
        if char == "\\":
            i += 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def _label_key(paragraph: str, m: re.Match[str]) -> str:
    """The key of the label in group 1 of ``m``, a match in the masked ``paragraph``: its text as written (a code span
    in it is not blanked, so two labels that are only code spans differ), case-folded, spaces collapsed."""
    return " ".join(paragraph[m.start(1) : m.end(1)].casefold().split())


def _reference_definitions(paragraph: str, masked: str, found: dict[str, str]) -> list[str]:
    """Add to ``found`` the reference definitions of ``paragraph``, masked as ``masked``: label (:func:`_label_key`)
    -> decoded destination. A definition cannot interrupt a paragraph, so only those at its start
    count, one after the other. A thematic break or a setext underline starts a new block, so a definition may follow
    one after prose.
    The first definition decides the label. Return all valid destinations for the file checks."""
    targets = []
    pos, block_start = 0, True
    while pos < len(masked):
        if rule := _THEMATIC_BREAK_RE.match(masked, pos):  # a break (or a setext underline) ends the block before it
            pos, block_start = rule.end(), True
        elif not block_start and (underline := _SETEXT_UNDERLINE_RE.match(masked, pos)):
            pos, block_start = underline.end(), True  # the heading above ends here, so a definition may follow
        elif (
            block_start
            and (m := _DEFINITION_RE.match(masked, pos))
            and _balanced(m.group(2))
            and (key := _label_key(paragraph, m))  # a blank label is no definition: the line is prose
        ):
            target = _unmask_brackets(m.group(2))
            targets.append(target)
            found.setdefault(key, _decoded_destination(target))
            pos = m.end()
        else:
            eol = masked.find("\n", pos)
            pos, block_start = (len(masked) if eol == -1 else eol + 1), False

    return targets


def _is_image(masked: str, open_at: int) -> bool:
    """Whether the ``[`` at ``open_at`` follows an unescaped ``!``."""
    if open_at < 1 or masked[open_at - 1] != "!":
        return False
    slashes = 0
    while open_at - 2 - slashes >= 0 and masked[open_at - 2 - slashes] == "\\":
        slashes += 1
    return slashes % 2 == 0


def _link_closes(paragraph: str, masked: str, definitions: dict[str, str]) -> tuple[list[tuple[int, Optional[str]]], str]:
    """The ``(index of "]", decoded destination)`` of each inline, reference, collapsed and shortcut link in ``masked``,
    and ``masked`` with the destinations and titles of the inline links blanked (their text is literal). ``paragraph``
    is ``masked`` as written, for the reference keys."""
    closes: list[tuple[int, Optional[str]]] = []
    chars = list(masked)
    consumed = 0
    inline_closes: set[int] = set()  # the "]" of each inline link: a shortcut there is that link's label
    for opened in _LINK_OPEN_RE.finditer(masked):
        if opened.start() < consumed:
            continue
        stop = _destination_stop(masked, opened.end())
        end = _LINK_END_RE.match(masked, stop) if stop is not None else None
        if end is not None:
            inline_closes.add(opened.start())
            closes.append((opened.start(), _decoded_destination(_unmask_brackets(masked[opened.end() : stop]))))
            consumed = end.end()
            chars[opened.end() : end.end() - 1] = " " * (end.end() - 1 - opened.end())
    literal = "".join(chars)
    pairs = _bracket_pairs(literal)
    for ref in _REFERENCE_RE.finditer(literal):
        key = _label_key(paragraph, ref)
        if ref.start() in pairs and key and key in definitions:  # an undefined reference is plain text, not a link
            closes.append((ref.start(), definitions[key]))
    for short in _SHORT_REFERENCE_RE.finditer(literal):
        if short.end() - 1 in inline_closes or _label_key(paragraph, short) not in definitions:
            continue
        full = _FULL_REFERENCE_RE.match(literal, short.end())
        if full and _label_key(paragraph, full) in definitions:
            continue  # ``[a][b]`` with ``b`` defined is the full reference, counted above; else ``[a]`` stands alone
        closes.append((short.start(1) + len(short.group(1)), None))  # a link, never a label read here
    return closes, literal


_LEADING_PARENTS = re.compile(r"^(?:\.\./)+")


def _descriptive_label(paragraph: str, start: int, close: int, destination: str) -> bool:
    """A URL label, or one bare code span spelling a parent-relative destination without its leading parents."""
    if destination.startswith("../"):
        label = paragraph[start + 1 : close]
        span = next(iter_code_spans(label), None)  # one code span that is the whole label, as the span reader reads it
        return bool(span and span.start() == 0 and span.end() == len(label)
                    and span.group(2).strip() == _LEADING_PARENTS.sub("", destination))
    return not destination.startswith("/") and is_uri(destination)


def _descriptive_labels(paragraph: str, masked: str, definitions: dict[str, str]) -> list[tuple[int, int]]:
    """The ``(start, end)`` of each link label in ``masked`` that describes its destination instead of naming a separate bundled file.

    The destination is inline, or a reference whose first definition in ``definitions`` has one. A code span in such a
    label is the link's text, not a file of the skill. A label that holds another link (an image is fine) is
    no link, as links do not nest. ``masked`` has its code spans blanked to the same length, so offsets match.
    A collapsed (``[a][]``) or shortcut reference is not read as a label (its label is its key), but one with a definition inside a label counts as a link there."""
    closes, literal = _link_closes(paragraph, masked, definitions)
    pairs = _bracket_pairs(literal)
    link_starts = sorted(pairs[c] for c, _ in closes if c in pairs and not _is_image(literal, pairs[c]))
    found: list[tuple[int, int]] = []
    for close, destination in closes:
        start = pairs.get(close)
        # mutation-ok[drop-clause]: every close _link_closes returns has its opener in ``pairs``; this guards the lookup
        if start is None or destination is None or not _descriptive_label(paragraph, start, close, destination):
            continue
        inner = bisect_right(link_starts, start)  # brackets pair up, so a link that starts inside the label ends inside it
        if not (inner < len(link_starts) and link_starts[inner] < close):
            found.append((start, close))
    return found


def _merged(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """``spans`` sorted, with the overlapping ones joined."""
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _inside(spans: list[tuple[int, int]], starts: list[int], pos: int) -> bool:
    """Whether ``pos`` is in one of the ``spans`` (:func:`_merged`), whose starts are ``starts``."""
    i = bisect_right(starts, pos) - 1
    return i >= 0 and pos < spans[i][1]


def labelled_paragraphs(lines: list[str]) -> list[tuple[int, str, list[tuple[int, int]]]]:
    """The paragraphs of ``lines`` as ``(index of its first line, text, label spans)``: the spans are the
    ``(start, end)`` of each link label that describes its destination (:func:`_descriptive_labels`), merged."""
    blocks = _paragraph_blocks(lines)
    paragraphs = [paragraph for _, paragraph in blocks]
    maskeds = [
        _unlinked_brackets(replace_code_spans(p, lambda m: " " * len(m.group()), not_after="\\")) for p in paragraphs
    ]
    definitions: dict[str, str] = {}
    for paragraph, masked in zip(paragraphs, maskeds, strict=True):
        _reference_definitions(paragraph, masked, definitions)
    return [
        (first, paragraph, _merged(_descriptive_labels(paragraph, masked, definitions)))
        for (first, paragraph), masked in zip(blocks, maskeds, strict=True)
    ]


def link_pieces(lines: list[str]) -> tuple[list[str], list[str]]:
    """The link destinations and the code-span texts of ``lines`` (outside fences), as written.

    A code span is matched by its run of backticks, across the lines of its paragraph, and its text is
    taken whole, except one in the label of a link with a URL destination (``[`examples/a.py`](https://...)``, or a reference to a definition with one),
    or a code span that is the full label and spells a parent-relative destination after its leading ../ segments.
    Those labels describe the destination. Inline links and block-start reference definitions share the masked paragraphs.
    """
    targets: dict[str, None] = {}
    spans: dict[str, None] = {}
    paragraphs = _paragraphs(lines)
    maskeds = [
        _unlinked_brackets(replace_code_spans(p, lambda m: " " * len(m.group()), not_after="\\")) for p in paragraphs
    ]
    definitions: dict[str, str] = {}
    # mutation-ok[flip-bool]: both lists are built from ``paragraphs``, so the zips never see unequal lengths
    block_targets = [_reference_definitions(p, m, definitions) for p, m in zip(paragraphs, maskeds, strict=True)]
    # mutation-ok[flip-bool]: as above
    for paragraph, masked, refs in zip(paragraphs, maskeds, block_targets, strict=True):
        labels = _merged(_descriptive_labels(paragraph, masked, definitions))
        label_starts = [a for a, _ in labels]
        for m in code_spans(paragraph):
            text = m.group(2).replace("\n", " ").strip()
            if text and not _inside(labels, label_starts, m.start()):
                spans[text] = None
        for target in _inline_destinations(masked):
            targets[target] = None
        targets.update(dict.fromkeys(refs))
    return list(targets), list(spans)
