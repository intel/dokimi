# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A shell command without its comments, for the command rules of :mod:`~dokimi.repos.security`.

A rule that no longer sees a text misses what is in it, so only what is certain to be a comment goes: one of the command
itself, and a comment line of a heredoc body. The scan stops where it cannot tell what is quoted, and the text from there on
stays as it is: a comment that is kept is noise, a command that is dropped is a miss.
"""

from __future__ import annotations

import re

from dokimi.text_spans import COMMAND_SCOPES, quote_after, quote_inert, quote_step, starts_word

from .shell_walk import _HEREDOC

# what is checked between two quotes: a `<<`, a subscript, a `case` in a substitution, a `#` after `=~`, and what a `$` or `<` opens that the quote scanner does not follow
_LIVE = re.compile(r"(?<!<)<<(?!<)|[<$]\\\n|\$\[|\$\{[\s|(\\]|(?:(?<=\w)|(?<=\\\n))\[|=~(?:[ \t]|\\\n)*#|\bc(?:\\\n)*a(?:\\\n)*s(?:\\\n)*e\b")
_PLAIN_SUBSCRIPT = re.compile(r"""\[(?:[\w$@*+\-.,:/%= \t]|"[\w ./:-]*"|'[\w ./:-]*')*\]""")  # bash reads a subscript whole, a `#` in it too
_PLAIN_ANSI = re.compile(r"\$'[^'\\]*(?:\\[^'][^'\\]*)*'")  # no `\'` in it: the same string in every shell, and in a `${...}`
_PLAIN_WORD = re.compile(r"[\w.+'\"-]*")  # a heredoc's delimiter, when one of ``_WORD_END`` ends it
_WORD_END = (" ", "\t", "\n", ";", "&", "|", "<", ">", ")")
_EXPANDS = re.compile(r"[$`\\]")
_JOINS_TABS = re.compile(r"\\\n\t")  # `<<-` takes the tabs off, so the next line goes on in the same word
_DEPTH = 2  # a heredoc body, and a body in it


def without_comments(text: str) -> str:
    """``text`` with each comment cut down to its ``#``, which keeps the words around it apart."""
    out, pos = [], 0
    for start, end in _comments(text):
        out += [text[pos:start], "#"]
        pos = end
    return "".join(out) + text[pos:]


class _Reader:
    """The comments ``found`` in ``text`` up to ``at``, where the quote stack ``quote`` is open; ``at`` is the end of the text once the scan has to stop."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.found: list[tuple[int, int]] = []
        self.quote, self.at = "", 0
        self.parens = 0  # the open parentheses outside any substitution: a subshell, an array or a pattern
        self.lines = text + "\n"  # each line has an end, the last one too
        self.ended = -1  # the newline that ended the last comment

    def _step(self, m: re.Match[str], quote: str) -> tuple[str, int]:
        """:func:`~dokimi.text_spans.quote_step`, which also keeps the comments and stops at a quote whose end is not certain."""
        mark, top = m.group(), quote[-1:]
        if mark == "#" and top in ("", *COMMAND_SCOPES):
            return self._hash(m.start(), quote)
        if self._uncertain(m, top):
            return quote, len(self.text)
        if not quote and mark in ("(", ")"):
            self.parens = max(0, self.parens + (1 if mark == "(" else -1))
        return quote_step(self.text, m, quote)

    def _uncertain(self, m: re.Match[str], top: str) -> bool:
        """Whether the mark ``m`` starts what the quote scanner may end elsewhere than a shell: a backtick, a single quote in a ``"${...}"``, a ``$'...'`` with a ``\\'``."""
        mark = m.group()
        if mark == "`":  # bash reads to the next one, whatever is quoted between them
            return top != "'"
        if top == "[":
            return mark == "'"
        return mark == "$" and top not in ("'", '"') and self.text.startswith("'", m.end()) and not _PLAIN_ANSI.match(self.text, m.start())

    def _hash(self, at: int, quote: str) -> tuple[str, int]:
        """The scan after the ``#`` at ``at``: past the comment it starts, on in the word it is in, or stopped where that is not certain."""
        text, before = self.text, self.text[at - 1:at]
        if at != self.ended + 1:  # not at the start, nor right after the newline that ended a comment
            if before in ("(", ")", "|") or text.endswith("\\\n", 0, at):  # `$(a)#b`, `=~ a|#b` and a joined line go on in a word, `(ls)#b` does not
                return quote, len(text)
            if before not in (" ", "\t", "\n", ";", "&") or not starts_word(text, at):
                return quote, at + 1
        if quote or self.parens:
            return quote, len(text)
        self.ended = self.lines.find("\n", at)
        self.found.append((at, self.ended))
        return quote, self.ended

    def _to(self, end: int) -> int:
        self.quote, self.at = quote_after(self.text, self.at, end, self.quote, self._step)
        return self.at

    def commands(self, end: int, opener: int | None = None) -> bool:
        """Read on to ``end``, where the only heredoc is the one at ``opener``; whether what is quoted there is certain."""
        # `at` past `end`: the scan stopped, or the newline there is escaped or in a `$'...'`
        return not any(self._unread(c, opener) for c in _LIVE.finditer(self.text, self.at, end)) and self._to(end) == end

    def _unread(self, c: re.Match[str], opener: int | None) -> bool:
        """Whether ``c`` (a match of ``_LIVE``), which the scan now reads up to, starts something it does not read as the shell does."""
        what, read = c.group(), self._to(c.start())
        plain = self.quote[-1:] == "'" if what[0] == "$" else quote_inert(self.quote)  # a `$` opens in double quotes too
        live = read <= c.start() and not plain
        if what == "<<":
            return live != (c.start() == opener)
        if what[-1] == "[":
            return live and not _PLAIN_SUBSCRIPT.match(self.text, c.end() - 1)
        return live and (what[0] != "c" or bool(self.quote))  # `case`: its patterns end in a `)`, which only a substitution's end is taken for


def _comments(text: str, depth: int = 0) -> list[tuple[int, int]]:
    """The ``(start, end)`` of each comment of ``text`` that is certain, those in heredoc bodies up to ``_DEPTH`` included."""
    reader = _Reader(text)
    for m, end in _HEREDOC.matches(text):
        word_end = m.end(2) + len(m.group(1))
        if (not reader.commands(m.end(3), m.start()) or reader.parens or reader.quote not in ("", "(", '"(')
                or not (_PLAIN_WORD.fullmatch(text, m.start(2), word_end) and text.startswith(_WORD_END, word_end))):
            return reader.found
        body, last = m.end(3) + 1, m.group().rpartition("\n")[2]
        tabs = text.startswith("<<-", m.start())
        delimiter = _HEREDOC.delimiter(m)
        closed = (last.lstrip("\t") if tabs else last) == delimiter  # the pattern takes blanks around it, a shell does not
        stop = m.end() - len(last) if closed else end
        if reader.quote and delimiter in text[body:stop]:  # in a `$(...)` bash also ends a body at `EOF)`
            return reader.found
        cut = None if m.group(1) and not tabs else _JOINS_TABS if m.group(1) else _EXPANDS
        if depth < _DEPTH:
            reader.found += _body_comments(text, body, stop, cut, depth + 1)
        if not closed or (not m.group(1) and "\\\n" in text[body:stop]):  # an unquoted body's lines are joined, the closing one too
            return reader.found
        reader.at = end
    reader.commands(len(text))
    return reader.found


def _body_comments(text: str, body: int, stop: int, cut: re.Pattern[str] | None, depth: int) -> list[tuple[int, int]]:
    """The comment lines of the heredoc body ``text[body:stop]``, read as a script of its own up to the line with the first ``cut``; not its ``#!`` line, which the kernel reads."""
    if cut and (c := cut.search(text, body, stop)):
        stop = max(body, text.rfind("\n", body, c.start()))
    inner, found = text[body:stop], []
    for start, end in _comments(inner, depth):
        line = inner.rfind("\n", 0, start) + 1
        if not inner[line:start].strip(" \t") and (line or not inner.startswith("#!", start)):
            found.append((body + start, body + end))
    return found
