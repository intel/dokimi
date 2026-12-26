# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``case`` blocks, ``[[ ... ]]`` tests and arithmetic open inside a ``$(...)``, which `shell._substitution_end` walks.

A ``)`` that ends a ``case`` pattern or closes a process substitution is no closer of the substitution around it.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

_PLAIN_WORD = re.compile(r"[^\s;&|()<>`'\"\\$#]+(?:(?:\\\n)+[^\s;&|()<>`'\"\\$#]+)*")  # a word of no quote, expansion or operator: ``case``, ``esac``, a pattern; a run of backslash-newlines inside it continues it
_BODY_START = {"{", "case"}  # the words after `function name` that start its body and are no command word (`if` and `while` are in `_AFTER_KEYWORD`)
_AFTER_KEYWORD = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}  # a command word follows these


class Cases:
    """The ``case`` blocks open inside a ``$(``: the paren depth each was opened at, and whether the next word is a
    command word. A ``)`` at the depth of the innermost block ends a pattern; it closes nothing."""

    def __init__(self) -> None:
        self.arith: list[int] = []  # the depth inside each arithmetic `$((` open, where `case` is a variable
        self.frames: list[tuple[int, list[int]]] = []  # per `$(` open inside arithmetic: the depth inside it, and the arithmetic it interrupts
        self.depths: list[int] = []
        self.patterns: list[bool] = []  # per open block: reading patterns (after `in` or `;;`), not an arm's commands
        self.command = True
        self.headed: list[bool] = []  # per open block: its header's `in` was read
        self.subjects: list[bool] = []  # per open block: its subject word is not read yet, so an `in` is the subject
        self.function = 0  # 2 after a command-position `function`, 1 after the name that follows it
        self.first = False  # the last word read was the `in` that opens a block's patterns: an `esac` next is no pattern
        self.tick = False  # a backtick substitution is open: its closing backtick is no command position
        self.timing = False  # the last word read was a command-position `time`: `-p` keeps the command position
        self.tests: list[int] = []  # the depth of each `[[ ... ]]` open, where `case` is an operand (not in a `$(...)` nested in it)
        self.groups: list[int] = []  # per `[[ ... ]]`: the grouping `(` open in it, where `case` is an operand still
        self.subs: list[int] = []  # the depth inside each `$(` open
        self.closed = -1  # where the last `$(` closed
        self.saved: list[tuple[tuple[Any, ...], bool]] = []  # the blocks, `[[ ... ]]` and arithmetic around each backtick substitution open

    def word(self, text: str, j: int, d: int) -> int:
        """Read the plain word at ``j``, opening a ``case`` or closing one at ``esac``; where it ends (``j``: no word)."""
        m = _PLAIN_WORD.match(text, j)
        if not m:
            return j
        end = past_continuations(text, m.end())
        word, after = m.group().replace("\\\n", ""), text[end:end + 1]
        first, self.first = self.first, False
        subject = bool(self.subjects) and self.depths[-1:] == [d] and self.subjects[-1]  # the word after `case`: `in` there is the subject
        if subject:
            self.subjects[-1] = False
        timing, self.timing = self.timing, self.command and word == "time"
        word = "" if self.glued(text, j) or (word == "]]" and after not in " \t\n;&|<>()") else word  # the rest of a word that began with a quote, expansion or closing backtick (`in` of `"x"in`), or a `]]` that goes on as `]]$x`
        defining, self.function = self.function, 2 if self.command and word == "function" and after in " \t\n" else max(self.function - 1, 0)
        self.command = self.command or (defining == 1 and word in _BODY_START)  # `function f {`, `function f case x in ...`: the compound command after the name is the body
        in_test = bool(self.tests) and d - self.tests[-1] == self.groups[-1]
        if self.arith or (in_test and word != "]]"):  # `case` is a variable in `$((...))` and an operand in `[[ ... ]]`
            pass
        elif self.command and word == "[[" and after in " \t\n" and not self.reading_patterns(d):  # a pattern `[[` is a word
            self.tests.append(d)
            self.groups.append(0)
        elif word == "]]":
            if in_test:
                self.tests.pop()
                self.groups.pop()
        elif self.command and word == "case" and after in " \t\n" and not self.reading_patterns(d):  # a pattern `case` is a word
            self.depths.append(d)
            self.patterns.append(True)
            self.headed.append(False)
            self.subjects.append(True)
        elif (self.command or first) and word == "esac" and self.depths[-1:] == [d] and after in " \t\n;&|<>)`":
            self.depths.pop()  # `first`: `case x in esac` has no arm, and the first word after `in` ends it
            self.patterns.pop()
            self.headed.pop()
            self.subjects.pop()
        elif word == "in" and not subject and self.depths[-1:] == [d] and self.patterns[-1] and not self.headed[-1]:
            self.first = self.headed[-1] = True  # only the header's `in`: a pattern named `in` is a word
        self.command = self.command and (word in _AFTER_KEYWORD or (timing and word == "-p"))
        return m.end()

    def glued(self, text: str, j: int) -> bool:
        """Whether the word at ``j`` continues the word before it, which ends in a quote, an expansion or a closing backtick."""
        while text.endswith("\\\n", 0, j):  # a continued line between the two changes nothing
            j -= 2
        prev = text[j - 1] if j else " "
        return not (prev.isspace() or prev in ";&|<>(" or (prev == ")" and self.closed != j - 1) or (prev == "`" and self.tick))

    def reading_patterns(self, d: int) -> bool:
        """Whether depth ``d`` is where the innermost block reads its patterns (a pattern may be wrapped in ``(...)``)."""
        return bool(self.depths) and self.patterns[-1] and (d == self.depths[-1] or (d == self.depths[-1] + 1 and not self.in_substitution(d)))

    def in_substitution(self, d: int) -> bool:
        """Whether ``d`` is the depth inside an open ``$(``. ``subs`` only grows deeper, so no scan of it is needed."""
        i = bisect_left(self.subs, d)
        return i < len(self.subs) and self.subs[i] == d

    def start(self, text: str, j: int) -> None:
        """Note the character at ``j``: a command word starts with no backslash, quote or ``$``, but a continued line changes nothing."""
        if text[j] in "\\'\"$" and text[j:j + 2] != "\\\n":
            self.command = self.first = False
        if text[j] in "\\'\"$`" and text[j:j + 2] != "\\\n" and self.subjects:
            self.subjects[-1] = False  # a quoted or expanded subject: `case "in" in`, `case `x` in`

    def nest(self, ch: str, prev: str, d: int) -> None:
        """Note a ``$(`` (the depth inside it) and a grouping paren of the ``[[ ... ]]`` open at depth ``d``."""
        if ch == "(" and (prev == "$" or (prev in "<>" and not self.arith and not self.tests)):  # `<(` and `>(` close at a `)` that is no pattern's
            self.subs.append(d + 1)
        elif self.tests and d - self.tests[-1] == self.groups[-1]:
            self.groups[-1] += (ch == "(") - (ch == ")" and self.groups[-1] > 0)

    def paren(self, text: str, j: int, d: int) -> int:
        """How the character at ``j`` changes the depth ``d`` (a ``case`` pattern's ``)`` changes none), and what a command word follows."""
        ch, prev = text[j], text[j - 1]
        if ch == "(" and prev == "$" and self.arith:  # a `$(` in arithmetic: its commands are not arithmetic  # mutation-ok[drop-clause]: with no arithmetic open the frame holds an empty list, restored as it was
            self.frames.append((d + 1, self.arith))
            self.arith = []
        self.nest(ch, prev, d)
        if ch == "(" and prev == "(":
            self.arith.append(d + 1)  # `$((` or a command's `((`: the depth its two parens reach
        in_case = bool(self.depths) and self.depths[-1] == d
        pattern = self.reading_patterns(d)  # a `|` here separates patterns
        self.switch(ch)
        self.tick = self.tick != (ch == "`")
        self.command = ch in ";&(\n" or (ch == "`" and self.tick) or (ch == "|" and not pattern) or (self.command and ch.isspace()) or (ch == ")" and (in_case or empty_parens(text, j)))  # `f() { ...; }`: the function body follows
        if ch == ")" and self.depths[-1:] == [d - 1] and not self.in_substitution(d):  # not the `)` of a `$(` nested in an arm
            self.command = True  # after a pattern `(x)` a command word follows
        if ch == ")" and pattern:
            self.patterns[-1] = False
        elif ch in ";&" and prev == ";" and in_case:
            self.patterns[-1] = True  # `;;` and `;&` end an arm: patterns follow
        step = 0 if ch == ")" and in_case else (ch == "(") - (ch == ")")
        if self.frames and d + step < self.frames[-1][0]:
            self.arith = self.frames.pop()[1]
        if self.arith and d + step < self.arith[-1]:
            self.arith.pop()
        if self.tests and d + step < self.tests[-1]:  # the `$(` the `[[` was in closed with no `]]`
            self.tests.pop()
            self.groups.pop()
        if self.subs and d + step < self.subs[-1]:
            self.subs.pop()
            self.closed = j  # the `)` of a `$(`: a word right after it continues that word
        return step

    def switch(self, ch: str) -> None:
        """At a backtick, enter a substitution with no ``case`` open, or leave it for the blocks of the text around it."""
        if ch != "`":
            return
        if self.tick:  # an open backtick pushed the blocks around it, so `saved` is not empty
            (self.depths, self.patterns, self.headed, self.subjects, self.tests, self.groups, self.arith, self.frames), self.first = self.saved.pop()
        else:
            self.saved.append(((self.depths, self.patterns, self.headed, self.subjects, self.tests, self.groups, self.arith, self.frames), self.first))
            self.depths, self.patterns, self.headed, self.subjects, self.tests, self.groups, self.arith, self.frames, self.first = [], [], [], [], [], [], [], [], False


def past_continuations(text: str, j: int) -> int:
    """Where ``j`` lands after the backslash-newlines at it: a continued line between a word and what follows changes nothing."""
    while text.startswith("\\\n", j):
        j += 2
    return j


def empty_parens(text: str, j: int) -> bool:
    """Whether the ``)`` at ``j`` closes a ``(`` with only blanks between and no ``$`` before it, as in ``f()`` or ``f ( )``, not ``$()``."""
    k = j - 1
    while k > 0 and text[k] in " \t":
        k -= 1
    return text[k] == "(" and text[k - 1:k] != "$"
