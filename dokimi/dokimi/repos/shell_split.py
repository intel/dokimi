# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A shell script split into its parts, for :func:`~dokimi.repos.shell_walk.shell_reads`."""

from __future__ import annotations

import re
from typing import NamedTuple

from dokimi.text_spans import parenthesis_pairs

# ``case`` and ``esac`` as words; a ``case`` takes a word after it, so ``a|case)`` is a pattern
_CASE_WORD = re.compile(r"case(?=[ \t\n])|esac(?=[\s;&|)`]|$)")
_IN_END = re.compile(r"(?<![^\s;&|()`])in$")
_KEYWORD_END = re.compile(r"(?<![^\s;&|()`])(?:if|then|else|elif|do|while|until|!|\{|time)$")
TEST_END = re.compile(r"(?<=\s)\]\](?![^\s;&|<>()`])")


class Part(NamedTuple):
    """One part of a script: its text, the operator after it, whether it is in a subshell, and its outer text."""

    text: str
    after: str  # ``&&``, ``||``, ``;``, ``&``, or ``""`` after the last part (a newline is ``;``)
    in_subshell: bool  # inside ``( ... )`` or backticks, or holding a parenthesis or a backtick
    outer: str  # the text in the script's own shell: what is inside ``( ... )`` or backticks is left out


def split_script(script: str) -> list[Part]:
    """Each part of ``script``, split at unquoted ``&&``, ``||``, ``;``, ``&`` and newlines. Substitutions,
    ``[[ ... ]]`` tests, and ``(( ... ))`` arithmetic retain their inner separators. A ``#``
    that starts a word begins a comment, which runs to the end of the line and is dropped. A part inside ``( ... )``,
    or holding a parenthesis, is in a subshell."""
    splitter = _Splitter(script)
    i = 0
    while i < len(script):
        i = splitter.step(i)
    splitter.flush("")
    return splitter.parts


def substitution_end(text: str, at: int, found: dict[int, int] | None = None) -> int:
    """The index past the ``)`` that closes a ``$(`` just before ``at``, as :func:`split_script` reads it (the ``$(`` is
    taken as open, at ``at - 2``, and ``text[at - 2:at]`` is not checked, so ``at`` may be 0): nested
    parentheses counted, a ``case`` pattern's ``)`` not (``$(case $x in a) echo;; esac)``), a ``$(`` in double quotes
    read as a substitution of its own (``$(echo "$(echo ")")")``); the end if none does. ``found`` gets what this
    function returns for each ``$(`` read on the way, by where its code starts, and answers a later call at one of
    them: a caller that keeps it for one ``text`` reads each nested ``$(`` once, not again from each opener."""
    found = {} if found is None else found
    if at in found:
        return found[at]
    splitter = _Splitter(text)
    splitter.nested = True
    splitter.open("$(")
    starts = [at]  # per open frame, innermost last: where its code starts if it is a ``$(``, -1 for a ``(`` or a ``case``
    while at < len(text) and splitter.opened:
        depth = len(splitter.opened)
        at = splitter.step(at)
        if len(splitter.opened) > depth:
            starts.append(at if splitter.opened[-1] == "$(" else -1)  # mutation-ok[bump-int]: any negative value marks a frame that is no ``$(``
        elif len(splitter.opened) < depth and (start := starts.pop()) >= 0:
            found[start] = at
    found.update((start, at) for start in starts if start >= 0)  # a ``$(`` still open runs to where the scan ends
    return at


def close_of(text: str, j: int, found: dict[int, int] | None = None) -> int:
    """The index of the ``)`` that closes a ``$(`` whose code starts at ``j``, ``len(text)`` if none does: parentheses
    count, a quote is read as the shell reads it (a ``)`` in quotes does not close it) and a nested ``$( )`` is skipped
    whole. ``found`` gets what this function returns for each ``$(`` read on the way, by where its code starts, and
    for a ``$((`` by where its expression starts, so a caller that keeps it reads each nested one once."""
    return _nest(text, j, {} if found is None else found)[0]


def max_nesting(text: str) -> int:
    """The most ``$(`` (a ``$((`` is one) open at once in a masked script, in one pass that reads them as
    :func:`close_of` does; one never closed is open to the end of the script."""
    most, j = 0, 0
    while j < len(text):  # the script is read as the code of a ``$(``: a stray ``)`` ends that code, and the next starts after it
        j, deepest = _nest(text, j, {})
        most, j = max(most, deepest), j + 1
    return most


def _nest(text: str, j: int, found: dict[int, int]) -> tuple[int, int]:
    """:func:`close_of`, and the most ``$(`` open at once inside the code."""
    quote, depth, most = "", 0, 0
    outer = [(j, "", 0, 0)]  # where each ``$(`` still open starts, innermost last, with the quote and depth around it and its level  # mutation-ok[bump-int]: the outermost frame's quote and depth are restored only before the return, which reads neither
    while j < len(text):
        c = text[j]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            j += 1
        elif c == "'" and not quote:
            quote = "'"
        elif c == '"':
            quote = "" if quote == '"' else '"'
        elif text.startswith("$(", j):
            level, arithmetic = outer[-1][3] + 1, text.startswith("(", j + 2)
            outer += [(j + 2, quote, depth, level)] + [(j + 3, "", 0, level)] * arithmetic  # a ``$((``: its expression is read as the code of a ``$(`` inside it, to the ``)`` that closes its ``(``
            quote, depth, j, most = "", 0, j + 1 + arithmetic, max(most, level)
        elif not quote and c in "()":
            depth += 1 if c == "(" else -1
            if depth < 0:
                start, quote, depth, _ = outer.pop()
                found[start] = j
                if not outer:
                    return j, most
        j += 1
    found.update((frame[0], len(text)) for frame in outer)  # a ``$(`` still open runs to the end
    return len(text), most


class _Splitter:
    """The state of ``split_script``: the parts so far, the one being built, the open quote and parentheses."""

    def __init__(self, script: str) -> None:
        self.script = script
        self.parts: list[Part] = []
        self.cur: list[str] = []
        self.outer: list[str] = []  # the text of the part being built that is outside any parenthesis or backtick
        self.quote = ""
        self.opened: list[str] = []  # open parentheses, ``[[`` tests and, inside a ``$(``, ``case``, innermost last
        self.pairs: dict[int, int] | None = None  # matched once if we see a possible ``(( ... ))`` command
        self.test_close = -1  # the next possible ``]]``, or len(script) when none follows
        self.framed: list[str] = []  # the frames of ``opened`` that are no ``(``, innermost last, so a ``case`` reads the innermost one without a scan of the stack (#1830)
        self.dollars = 0  # how many ``$(`` ``opened`` holds
        self.paren = False  # the part being built holds a parenthesis
        self.tick = False  # inside a backtick substitution, a subshell as ``$( )`` is
        self.cases: list[list[int]] = []  # per open ``case``, innermost last: where its word is and where its last pattern's ``)`` is (-1 for none), after which a command word starts
        self.nested = False  # read a ``$(`` in double quotes as a substitution, with its own quotes
        self.resume: list[tuple[int, str]] = []  # per such ``$(``: how many were open before it, and the quote to resume

    def add(self, text: str) -> None:
        self.cur.append(text)
        if not self.tick and self.opened in ([], ["[["]):
            self.outer.append(text)

    def flush(self, op: str) -> None:
        """End the part being built at ``op``."""
        text = "".join(self.cur).strip()
        if text:
            in_subshell = self.paren or bool(self.opened) or self.tick
            self.parts.append(Part(text, op if op != "\n" else ";", in_subshell, "".join(self.outer).strip()))
        self.cur, self.outer = [], []
        self.paren = bool(self.opened) or self.tick

    def open(self, frame: str) -> None:
        self.opened.append(frame)
        if frame != "(":
            self.framed.append(frame)
        self.dollars += frame == "$("

    def close(self) -> None:
        frame = self.opened.pop()
        if frame != "(":
            self.framed.pop()
        self.dollars -= frame == "$("

    def step(self, i: int) -> int:
        """Take the text at ``i``; the index to continue at."""
        script, c = self.script, self.script[i]
        if self.quote:
            return self._quoted(i)
        if c in "'\"":
            self.quote = c
            self.add(c)
        elif c == "\\" and i + 1 < len(script):
            self.add(c + script[i + 1])
            return i + 2
        elif c == "#" and (i == 0 or script[i - 1] in " \t\n;&|()"):
            end = script.find("\n", i)  # the comment ends at the newline, which still splits
            return len(script) if end < 0 else end
        elif c == "`":
            self.paren, self.tick = True, not self.tick
            self.cur.append(c)
        elif c in "()":
            self._paren(i)
        elif c in "[]" and self._test_brackets(i):
            return i + 2
        else:
            return self._operator(i)
        return i + 1

    def _test_brackets(self, i: int) -> bool:
        """Keep the list operators inside a standalone ``[[ ... ]]`` expression together."""
        script = self.script
        pair, after = script[i:i + 2], script[i + 2:i + 3]
        if pair == "[[" and after.isspace() and self._command_word(i):
            # Reuse the lookahead until we pass it, so repeated unmatched openers scan the tail only once.
            if self.test_close < i:
                match = TEST_END.search(script, i + 2)
                self.test_close = match.start() if match else len(script)
            if self.test_close == len(script):
                return False
            self.open("[[")
        elif pair == "]]" and self.opened[-1:] == ["[["] and TEST_END.match(script, i):
            self.close()
        else:
            return False
        self.add(pair)
        return True

    def _paren(self, i: int) -> None:
        """Take the parenthesis at ``i``; a ``)`` in an open ``case`` ends a pattern, not what holds the case."""
        self.paren = True
        top = self.opened[-1:]
        if self.script[i] == "(":
            arithmetic = self.script[i - 2:i] == "$(" or self.script[i - 1:i] == "(" and top == ["("] and self._arithmetic_closes(i)
            self.open("$(" if self.script[i - 1:i] == "$" else "((" if arithmetic else "(")
        elif top not in ([], ["case"]):
            self.close()
            if self.resume and len(self.opened) == self.resume[-1][0]:
                self.quote = self.resume.pop()[1]
        if self.script[i] == ")" and top != ["$("] and self.opened[-1:] == ["case"]:
            self.cases[-1][1] = i
        self.cur.append(self.script[i])

    def _arithmetic_closes(self, inner: int) -> bool:
        """The inner parenthesis of a bare ``((`` must close immediately before its outer one."""
        if self.dollars:
            # A substitution already retains all its list operators, and its quotes are its own.
            return True
        if self.pairs is None:
            self.pairs = parenthesis_pairs(self.script, skip_quoted=True)
        close = self.pairs.get(inner)
        return close is not None and self.pairs.get(inner - 1) == close + 1

    def _case_word(self, i: int) -> str:
        """``case`` or ``esac`` at ``i`` as a command word inside a ``$(``, which opens or closes a ``case`` there;
        ``""`` for any other text."""
        m = _CASE_WORD.match(self.script, i)
        if not m or not self.dollars:
            return ""  # mutation-ok[return-none]: the one caller tests the word for truth, and ``None`` and ``""`` are both false
        if self.framed[-1] in ("((", "[[") or not (self._command_word(i) or m.group() == "esac" and self._empty_case(i)):
            return ""
        if m.group() == "case":
            self.open("case")
            self.cases.append([i, -1])  # mutation-ok[bump-int]: any value before the ``case`` word reads as no pattern yet
        elif self.opened[-1] == "case":
            self.close()
            self.cases.pop()
        return m.group()

    def _empty_case(self, i: int) -> bool:
        """Whether the ``esac`` at ``i`` follows the ``in`` of the innermost open ``case``, which has no pattern yet
        (``case x in esac``): a ``case`` with a pattern or a ``case`` inside it comes after the ``in``."""
        if self.opened[-1] != "case":
            return False  # mutation-ok[flip-bool,return-none]: the caller adds the ``esac`` whole or letter by letter, to the same text
        case_at, pattern_end = self.cases[-1]
        return pattern_end < case_at and bool(_IN_END.search(self.script[case_at:i].rstrip(" \t")))

    def _command_word(self, i: int) -> bool:
        """Whether the word at ``i`` is a command word: first in a list (``$(case``, ``;; esac``), after a ``case``
        pattern's ``)``, or after a blank and a keyword that is one (``then case``, not ``echo then case``)."""
        while True:
            before = self.script[max(0, i - 64):i]
            rest = before.rstrip(" \t")
            if not rest or rest[-1] in ";&|(`\n":
                return True
            if rest[-1] == ")":
                return bool(self.cases) and i - len(before) + len(rest) - 1 == self.cases[-1][1]
            keyword = _KEYWORD_END.search(rest) if rest != before else None
            if keyword is None:
                return False
            i = i - len(before) + keyword.start()

    def _quoted(self, i: int) -> int:
        script, c = self.script, self.script[i]
        self.add(c)
        if c == "\\" and self.quote == '"' and i + 1 < len(script):
            i += 1
            self.add(script[i])
        elif self.nested and self.quote == '"' and script.startswith("$(", i):
            self.resume.append((len(self.opened), self.quote))
            self.open("$(")
            self.quote = ""
            return i + 2
        elif c == self.quote:
            self.quote = ""
        return i + 1

    def _operator(self, i: int) -> int:
        script, c = self.script, self.script[i]
        two = script[i:i + 2]
        op = two if two in ("&&", "||") else c if c in ";\n" else ""
        if c == "&" and not op and script[i - 1:i] not in (">", "<", "|") and script[i + 1:i + 2] != ">":
            op = "&"
        if not op and (word := self._case_word(i)):
            self.add(word)
            return i + len(word)
        if not op or self.tick or self.dollars or self.framed[-1:] in (["[["], ["(("]):
            # A substitution or expression has its own operators, kept inside the part.
            self.add(c)
            return i + 1
        self.flush(op)
        return i + len(op)
