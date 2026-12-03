# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reading one ``Bash`` call as the commands it runs.

Not a shell parser: a walk over the line that knows quotes, backslashes, ``$(...)`` / backticks,
``[[ ... ]]``, ``(( ... ))``, ``&&``, ``||``, ``;``, ``&`` and newlines, and peels the compound-command syntax (``for``, ``if``,
``case``, ``( ... )``) and the wrappers (``sudo``, ``timeout 300``, ``nice -n 10``, ``VAR=1``,
``uv run``) off a command to find the program and the file it writes. Good for the lines agents
write; a line it cannot read gives a step of its own, never an exception. It does not follow a
command another one runs: ``find -exec sed -i ... {} +`` and ``xargs sed -i`` are ``find`` and
``xargs``, with no file written.
"""

from __future__ import annotations

import re
import shlex
from bisect import bisect_right
from pathlib import Path
from typing import Any

from dokimi.context.shell_edit import OPERATORS, edited_files
from dokimi.repos.shell_redirects import without_redirects
from dokimi.text_spans import HEREDOC_WORD, HeredocPattern

#: Separators between commands, and what each says about the status a call reports: ``a && b`` fails
#: as a whole when ``a`` does; after ``;``, a newline, ``||`` or ``&`` the status is a later command's.
HIDING = {";", "\n", "||", "&"}

_BLANKS = " \t\n(;&|"  # what a ``#`` may follow to start a comment
_TICK_COMMENT_END, _NEWLINE = re.compile(r"\\[`\\]|[\n`]"), re.compile(r"\n")  # a backslash escapes a backtick and a backslash in backticks
_SHELL_WRITERS = {"sed", "perl", "echo", "printf", "cat", "tee"}  # their output written to a file is an edit
_KEYWORDS = r"(?:if|then|else|elif|do|while|until|!|\{)"
_PLAIN_WORD = re.compile(r"[^\s;&|()<>`'\"\\$#]+(?:(?:\\\n)+[^\s;&|()<>`'\"\\$#]+)*")  # a word of no quote, expansion or operator: ``case``, ``esac``, a pattern; a run of backslash-newlines inside it continues it
_AFTER_KEYWORD = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}  # a command word follows these
_NO_COMMAND = re.compile(r"^(?:(?:for|select|fi|done|esac|in|function)\b|\}(?=[\s<>|&]|$))")
# `-i`, `-i.bak`, `-ni`, `--in-place`: the in-place flag by its tool's own option letters, so that
# `perl -Mstrict` is not an edit.
_IN_PLACE = {"sed": re.compile(r"^(-[nEsrzu]*i[^-\s]*|--in-place(=.*)?)$"),
             "perl": re.compile(r"^-[pnalw0-9]*i[^-\s]*$")}
_BRACE_SEQUENCE = re.compile(r"(?:(?:[+-]?[0-9]+)\.\.(?:[+-]?[0-9]+)|[A-Za-z]\.\.[A-Za-z])(?:\.\.[+-]?[0-9]+)?")
_CASE_HEADER = re.compile(rf"^(?:(?:\(|{_KEYWORDS}(?=\s))\s*)*case\b.*?\bin\b\s*")  # `\(` not `\(+`: a run of `(` splits one way (#932)
_HEREDOC_DELIMITER = r"(?<!<)<<-?\s*" + HEREDOC_WORD  # not ``<<<``, a here-string
_HEREDOC = HeredocPattern(re.compile(_HEREDOC_DELIMITER + r"([^\n]*)\n.*?\n\s*\2\s*(?=\n|$)", re.S), re.compile(_HEREDOC_DELIMITER),
                          re.compile(r"^(?=.|\n)(.*)$", re.M), re.compile(_HEREDOC_DELIMITER + r"([^\n]*)\n.*", re.S), word=2, gap=1, quote=1,
                          empty=re.compile(_HEREDOC_DELIMITER + r"([^\n]*)\n(?:[^\n]*\n)*?[\t\r]*(?=\n|$)"))


class _Scan:
    """The state of the walk over a shell line: the quote open, the ``((...))`` depth (a ``$(...)`` is read whole by
    `_substitution_end`), a backtick, the ``[[`` depth."""

    def __init__(self, command: str):
        self.text, self.i = command, 0
        self.cur: list[str] = []
        self.quote, self.depth, self.tick, self.test = "", 0, False, 0
        self.outer: list[tuple[str, int, int]] = []  # the string a `$(` opened in, with the depth and `[[` depth before it
        self.word, self.word_end = False, -1  # the open quote is in a heredoc delimiter word; where its last quoted piece ended
        self.tick_depth = 0  # the ``$(`` depth the open backtick started at  # mutation-ok[delete-statement]: read only while tick is set, and tick is set together with it

    def eat(self, n: int = 1, keep: bool = True) -> None:
        if keep:
            self.cur.append(self.text[self.i:self.i + n])
        self.i += n

    def step(self) -> str:
        """Consume the next piece; return the separator it was, if it was one."""
        ch, nxt = self.text[self.i], self.text[self.i + 1:self.i + 2]
        if self.quote:
            self.in_quote(ch, nxt)
        elif ch == "\\":  # a continued line is dropped; an escaped character is a word character
            self.eat(2, keep=nxt != "\n" or bool(self.outer))  # inside a string a continued line stays as written
        elif self.comment(ch, nxt):
            pass
        elif ch in "'\"`" or (ch == "$" and nxt in ("(", "'")) or (self.depth and (ch in "()" or ch + nxt == "${")):
            self.open_close(ch, nxt)
        elif self.bracket(ch + nxt):
            pass
        elif ch == "#" and not (self.depth or self.tick) and (not self.cur or self.cur[-1].isspace()):
            while self.i < len(self.text) and self.text[self.i] != "\n":  # a comment runs to the end of the line
                self.i += 1
        else:
            sep = "" if self.depth or self.tick or self.test else _separator(self.text, self.i)
            if sep:
                self.i += len(sep)
                return sep
            self.eat()
        return ""

    def in_quote(self, ch: str, nxt: str) -> None:
        """The next piece of an open string. A ``$(`` in a double-quoted string opens a substitution whose quotes are its own
        (``"$(echo "a\\nb")"``), unless the string is a heredoc delimiter word."""
        if ch == "\\" and self.quote == '"' and nxt:
            self.eat(2)
        elif ch == "$" and nxt == "(" and self.quote == '"' and not self.word:
            self.outer.append((self.quote, self.depth, self.test))
            self.quote, self.depth, self.test = "", self.depth + 1, 0
            self.eat(2)
        else:
            if ch == self.quote and self.word:
                self.word_end = self.i + 1
            self.quote = "" if ch == self.quote else self.quote
            self.eat()

    def comment(self, ch: str, nxt: str) -> bool:
        """A ``#`` that starts a word inside ``$(...)`` or backticks: keep the comment up to the newline (up to the closing backtick in backticks), reading no quote or parenthesis in it."""
        last = next((c for c in reversed(self.cur) if c != "\\\n"), "")  # a continued line kept in a string leaves the word boundary as it was
        starts = last and (last[-1] in _BLANKS or (last == "`" and self.tick)) and last[0] != "\\"  # an escaped blank is a word character; an opening backtick starts a word
        if not (ch == "#" and nxt != ")" and (self.depth or self.tick) and starts):
            return False
        self.eat(_comment_end(self.text, self.i, self.tick and self.depth == self.tick_depth) - self.i)
        return True

    def bracket(self, pair: str) -> bool:
        """``((``, ``[[`` or ``]]``: track and keep it, so ``;`` and ``&&`` inside do not split."""
        start = not self.cur or self.cur[-1][-1:].isspace() or self.cur[-1][-1:] in "(!"
        if pair == "((" and start:  # `(( i++ ))`, `for ((i=0; i<3; i++))`; `))` closes it as depth
            self.depth += 2
        elif pair == "[[" and start:
            self.test += 1
        elif pair == "]]" and self.test:
            self.test -= 1
        else:
            return False
        self.eat(2)
        return True

    def open_close(self, ch: str, nxt: str) -> None:
        """A quote, a backtick, ``$(`` or a parenthesis inside ``$(...)``: track it, keep it."""
        if ch in "'\"":
            self.quote, self.word = ch, self.in_delimiter()
        elif ch == "$" and nxt == "{":  # `${v:-(}`: kept whole, its parenthesis is no substitution's
            self.eat(_param_end(self.text, self.i) - self.i)
            return
        elif ch == "`":
            self.tick, self.tick_depth = not self.tick, self.depth
        elif ch == "$" and nxt == "'":  # `$'...'`: kept whole, a backslash escapes the next character
            self.eat(_ansi_c_end(self.text, self.i) - self.i)
            return
        elif ch == "$":  # `$(...)`: kept whole, ended where `_mask` ends it, an unquoted continued line dropped
            drops: list[int] = []
            end, start = _substitution_end(self.text, self.i + 2, drops), self.i
            for at in drops:
                self.cur.append(self.text[start:at])
                start = at + 2
            self.cur.append(self.text[start:end])
            self.i = end
            return
        else:
            self.depth += 1 if ch == "(" else -1
            if self.outer and self.depth == self.outer[-1][1]:  # the `)` that closes a `$(` opened inside a string: back in the string
                (self.quote, _, self.test), self.word = self.outer.pop(), False
        self.eat()

    def in_delimiter(self) -> bool:
        """Whether the quote opening here is a piece of a heredoc delimiter word: the word starts at ``<<``,
        or the quoted piece before it ended where the unquoted ones before this quote start (``<<"a"E"$("``)."""
        j = self.i
        while j and self.text[j - 1] not in " \t\n;&|<>()\"'":
            j -= 1
        return j == self.word_end or _after_heredoc_operator(self.text, j)


def _param_end(text: str, i: int) -> int:
    """Where the ``${`` that starts at ``i`` ends: past its ``}``, with quotes and nested ``${`` read whole."""
    d, j, quote = 1, i + 2, ""
    while j < len(text) and d:
        ch = text[j]
        if ch == "\\" and quote != "'":
            j += 1
        elif quote != "'" and text[j:j + 2] == "$(":  # `${v:-$(printf })}`: the `}` is the substitution's
            j = _substitution_end(text, j + 2, []) - 1
        elif quote != "'" and ch == "`":
            j += 1
            while j < len(text) and text[j] != "`":  # a backslash escapes the next character
                j += 2 if text[j] == "\\" else 1
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif text[j:j + 2] == "$'":  # `$'\''`: its escaped apostrophe does not close it
            j = _ansi_c_end(text, j) - 1
        else:
            d += (text[j:j + 2] == "${") - (ch == "}")
            j += text[j:j + 2] == "${"
        j += 1
    return min(j, len(text))


def _after_heredoc_operator(text: str, i: int) -> bool:
    """Whether ``<<`` or ``<<-``, not ``<<<``, and blanks come right before ``i``."""
    while i and text[i - 1] in " \t":
        i -= 1
    i -= 1 if text[i - 1:i] == "-" else 0
    return text[i - 2:i] == "<<" and text[i - 3:i - 2] != "<"


def _ansi_c_end(text: str, i: int) -> int:
    """Where the ``$'...'`` that starts at ``i`` ends: a backslash escapes the next character, an apostrophe too."""
    end = i + 2
    while end < len(text) and text[end] != "'":
        end += 2 if text[end] == "\\" else 1
    return min(end + 1, len(text))


def _comment_end(text: str, j: int, tick: bool) -> int:
    """Where the comment that starts at ``j`` ends: at its newline, or in a backtick substitution at the
    backtick that closes it (an escaped backtick does not)."""
    if not tick:
        found = _NEWLINE.search(text, j)
        return found.start() if found else len(text)
    return next((m.start() for m in _TICK_COMMENT_END.finditer(text, j) if len(m.group()) == 1), len(text))


def split_commands(command: str) -> list[tuple[str, str]]:
    """``(command, separator after it)`` for each command of a shell line.

    Heredoc bodies and comments are dropped (their lines are data); a separator inside quotes,
    after a backslash, or inside ``$(...)`` / backticks does not split."""
    command = _HEREDOC.sub(lambda m: f"<<{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}", command)
    out: list[tuple[str, str]] = []
    scan = _Scan(command)
    while scan.i < len(command):
        sep = scan.step()
        if sep:
            out.append(("".join(scan.cur), sep))
            scan.cur = []
    out.append(("".join(scan.cur), ""))
    return [(seg, sep) for seg, sep in _drop_case_labels(out) if seg and not seg.startswith("#")]


def _drop_case_labels(parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Segments without a ``case ... in`` header and the ``label)`` after it or after ``;;``;
    elsewhere ``word)`` closes a subshell (``(cd build && make) 2>&1``, ``b) (cd x && pytest) ;;``)."""
    out: list[tuple[str, str]] = []
    depth, label_next = 0, False
    for seg, sep in parts:
        text = seg.strip()
        if header := _CASE_HEADER.match(text):
            depth, label_next, text = depth + 1, True, text[header.end():]
        if depth and re.match(r"^esac\b", text):
            depth, label_next = depth - 1, False
        elif label_next and (label := re.match(r"^\(?[^\s()]+\)\s*", text)):
            label_next, text = False, text[label.end():]
            if inner := re.match(r"^case\b.*?\bin\b\s*", text):  # `x) case $y in y) ...`
                depth, label_next, text = depth + 1, True, text[inner.end():]
                if label := re.match(r"^\(?[^\s()]+\)\s*", text):
                    label_next, text = False, text[label.end():]
        if depth and not text and sep == ";" and out and out[-1][1] == ";":  # `;;` ends an arm
            label_next = True
        out.append((text, sep))
    return out


def _separator(command: str, i: int) -> str:
    ch, nxt, prev = command[i], command[i + 1:i + 2], command[i - 1:i] if i else ""
    if ch in ";\n":
        return ch
    if command[i:i + 2] in ("&&", "||"):
        return command[i:i + 2]
    if ch == "&" and nxt != ">" and prev not in (">", "<", "&"):  # not `&>`, `2>&1`, `<&3`
        return "&"
    return ""


def segments(command: str) -> list[str]:
    return [seg for seg, _ in split_commands(command)]


def tokens(segment: str) -> list[str]:
    """Shell words with unquoted operators (``|``, ``>``, ``>>``, ``2>&1``) as their own tokens, so a
    ``>`` or ``|`` inside quotes stays part of a word."""
    held: list[str] = []  # shlex has no ANSI-C quoting: a `$'...'` string is one placeholder word for it, put back after
    mark = next((c for c in map(chr, range(0xE000, 0x110000)) if c not in segment), "\ue000")  # a character the segment lacks, from the private-use area on: quote removal cannot join one from other characters
    masked = _mask(segment, held, mark)
    lex = shlex.shlex(masked, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""  # `$#` and `${#x}` are words; comments were already cut by split_commands
    try:
        words = list(lex)
    except ValueError:
        words = masked.split()  # an unbalanced quote elsewhere: still one word for each `$'...'` string
    placeholder = re.compile(f"{mark}(\\d+){mark}")
    return [placeholder.sub(lambda m: held[int(m[1])], w) for w in words]


class _Cases:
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
        end = _past_continuations(text, m.end())
        word, after = m.group().replace("\\\n", ""), text[end:end + 1]
        first, self.first = self.first, False
        subject = bool(self.subjects) and self.depths[-1:] == [d] and self.subjects[-1]  # the word after `case`: `in` there is the subject
        if subject:
            self.subjects[-1] = False
        timing, self.timing = self.timing, self.command and word == "time"
        word = "" if self.glued(text, j) or (word == "]]" and after not in " \t\n;&|<>()") else word  # the rest of a word that began with a quote, expansion or closing backtick (`in` of `"x"in`), or a `]]` that goes on as `]]$x`
        defining, self.function = self.function, 2 if self.command and word == "function" and after in " \t\n" else max(self.function - 1, 0)
        self.command = self.command or (defining == 1 and word == "{")  # `function f {`: the brace after the name opens the body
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
        return bool(self.depths) and self.patterns[-1] and (d == self.depths[-1] or (d == self.depths[-1] + 1 and d not in self.subs))

    def start(self, text: str, j: int) -> None:
        """Note the character at ``j``: a command word starts with no backslash, quote or ``$``, but a continued line changes nothing."""
        if text[j] in "\\'\"$" and text[j:j + 2] != "\\\n":
            self.command = self.first = False
        if text[j] in "\\'\"$`" and text[j:j + 2] != "\\\n" and self.subjects:
            self.subjects[-1] = False  # a quoted or expanded subject: `case "in" in`, `case `x` in`

    def nest(self, ch: str, prev: str, d: int) -> None:
        """Note a ``$(`` (the depth inside it) and a grouping paren of the ``[[ ... ]]`` open at depth ``d``."""
        if ch == "(" and prev == "$":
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
        self.command = ch in ";&(\n" or (ch == "`" and self.tick) or (ch == "|" and not pattern) or (self.command and ch.isspace()) or (ch == ")" and (in_case or _empty_parens(text, j)))  # `f() { ...; }`: the function body follows
        if ch == ")" and self.depths[-1:] == [d - 1] and d not in self.subs:  # not the `)` of a `$(` nested in an arm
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


def _past_continuations(text: str, j: int) -> int:
    """Where ``j`` lands after the backslash-newlines at it: a continued line between a word and what follows changes nothing."""
    while text.startswith("\\\n", j):
        j += 2
    return j


def _empty_parens(text: str, j: int) -> bool:
    """Whether the ``)`` at ``j`` closes a ``(`` with only blanks between and no ``$`` before it, as in ``f()`` or ``f ( )``, not ``$()``."""
    k = j - 1
    while k > 0 and text[k] in " \t":
        k -= 1
    return text[k] == "(" and text[k - 1:k] != "$"


def _quoted_step(text: str, j: int, quote: str) -> int:
    """Where the walk goes on after the character at ``j`` of the string ``quote`` is open in: the next one, or past a
    ``$(...)`` in a double-quoted string, whose quotes are its own (``"$(printf ")")"``)."""
    return _substitution_end(text, j + 2, []) if quote == '"' and text.startswith("$(", j) else j + 1


def _substitution_end(text: str, j: int, drops: list[int]) -> int:
    """Where the ``$(`` whose body starts at ``j`` ends: past the ``)`` that closes it. A ``#`` that starts a word,
    outside quotes and not escaped, comments out the rest of its line (up to the closing backtick of a backtick
    substitution opened inside), so its ``)`` is no closer. Nor is a quoted or escaped one, or a ``case`` pattern's.
    ``drops`` gets the index of each backslash that continues a line outside quotes."""
    d, quote, escaped, blank, tick, tick_d, cases = 1, "", False, True, False, 0, _Cases()
    while j < len(text) and d:
        ch = text[j]
        cases.start(text, j)
        if escaped:
            drops.extend([j - 1] if ch == "\n" and not quote else [])
            escaped, blank = False, blank and ch == "\n"  # a continued line leaves the word boundary as it was
            j += 1
            continue  # an escaped parenthesis is a word character
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote, blank = ("" if ch == quote else quote), False
            j = _quoted_step(text, j, quote)
            continue  # a parenthesis in a string is no closer
        elif ch == "$" and text[j + 1:j + 2] in ("'", "{"):  # `${v%%(*}` is read whole: its parenthesis is no substitution's
            j, blank = (_ansi_c_end if text[j + 1] == "'" else _param_end)(text, j), False
            continue
        elif ch in "'\"":
            quote, blank = ch, False  # mutation-ok[flip-bool]: the next character is read inside the quote and sets blank itself
        elif ch == "#" and blank and text[j + 1:j + 2] != ")":
            j = _comment_end(text, j, tick and d == tick_d)
            continue
        elif (end := cases.word(text, j, d)) > j:
            j, blank = end, False
            continue
        else:
            if ch == "`":
                tick_d = d
            tick = tick != (ch == "`")
            blank = ch in _BLANKS or (ch == "`" and tick)  # an opening backtick starts a word
            d += cases.paren(text, j, d)
        j += 1
    return j


def _hold(piece: str, held: list[str] | None, mark: str) -> str:
    """``piece`` as it is, or when ``held`` is given, one placeholder word for it (its index in ``held`` between two ``mark``), with the piece appended to ``held``."""
    if held is None:
        return piece
    held.append(piece)
    return f"{mark}{len(held) - 1}{mark}"


def _mask(text: str, held: list[str] | None = None, mark: str = "\ue000", *, mark_expansions: bool = False) -> str:
    """``text`` with each ``$(...)`` and backtick substitution replaced by one word, so its inner
    spaces, ``;`` and ``&&`` are not read as this command's. With ``held``, each ``$'...'`` string is replaced by
    one placeholder word too (see `_hold`), and appended to ``held``. When requested, mark expansions
    without evaluating them."""
    out, i, quote = [], 0, ""
    braces: list[tuple[int, bool]] = []
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'" and i + 1 < len(text):  # an escaped `$` or quote opens nothing
            out.append(text[i:i + 2])
            i += 2
            continue
        glob = not quote and (ch in "*?[" or ch == "~" and text[i - 1:i] in ("", *" \t=>:"))
        if mark_expansions and (glob or quote != "'" and ch in "$`"):
            out.append("EXPANSION")
        if quote:
            quote = "" if ch == quote else quote
        elif ch == "$" and text[i + 1:i + 2] == "'":
            end = _ansi_c_end(text, i)
            out.append(_hold(text[i:end], held, mark))
            i = end
            continue
        elif ch in "'\"":
            quote = ch
        if not quote and (substitution := _masked_substitution(text, i, mark_expansions)):
            i, masked = substitution
            out.append(masked)
            continue
        if mark_expansions and not quote:
            _mark_brace_expansion(text, i, braces, out)
        out.append(ch)
        i += 1
    return "".join(out)


def _masked_substitution(text: str, i: int, mark_expansions: bool) -> tuple[int, str] | None:
    """Skip constructs whose contents do not participate in the outer brace expansion."""
    if text[i:i + 2] == "$(":
        return _substitution_end(text, i + 2, []), "SUBST"
    if text[i] == "`":
        end = text.find("`", i + 1)
        return (len(text) if end < 0 else end + 1), "SUBST"
    if mark_expansions and text[i:i + 2] == "${":
        end = _param_end(text, i)
        return end, text[i:end]
    return None


def _mark_brace_expansion(text: str, i: int, braces: list[tuple[int, bool]], out: list[str]) -> None:
    """Mark a matched, unquoted brace pair with an alternative or a sequence in the same word."""
    ch = text[i]
    if ch == "{":
        braces.append((i + 1, False))
    elif ch in " \t\r\n|&;<>()":
        braces.clear()
    elif braces and ch == ",":
        start, _ = braces[-1]
        braces[-1] = (start, True)
    elif braces and ch == "}":
        start, alternatives = braces.pop()
        if alternatives or _BRACE_SEQUENCE.fullmatch(text, start, i):
            out.append("EXPANSION")


def parens(segment: str) -> tuple[int, int]:
    """How many ``(`` and ``)`` a segment has outside quotes, ``$(...)``, backticks and backslashes:
    the subshells it opens and closes (``(cd sub``, ``make)``)."""
    opens = closes = 0
    quote, escaped = "", False
    masked, i = _mask(segment), 0
    while i < len(masked):
        ch, i = masked[i], i + 1
        if escaped:
            escaped = False
        elif ch == "$" and masked[i:i + 1] == "'" and not quote:
            i = _ansi_c_end(masked, i - 1)
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        else:
            opens, closes = opens + (ch == "("), closes + (ch == ")")
    return opens, closes


def clean(segment: str) -> str:
    """The command of a segment without the compound-command syntax around it:
    ``do black $f`` -> ``black $f``, ``(cd sub`` -> ``cd sub``, ``make) 2>&1`` -> ``make 2>&1``; a
    ``for`` header, ``(( ... ))``, ``fi``, ``done`` leave nothing. Case labels were dropped by
    `split_commands`, which knows the ``case ... in`` block."""
    text = segment.strip()
    if text.startswith("(("):
        return ""
    while True:
        before = text
        text = re.sub(rf"^(?:\(+|{_KEYWORDS}(?=\s|$))\s*", "", text)
        if text == before:
            break
    if _NO_COMMAND.match(text) or text.startswith("case "):
        return ""
    return _drop_unopened(text) if text.count(")") > text.count("(") else text


def _drop_unopened(text: str) -> str:
    """``text`` without each unquoted ``)`` no ``(`` opened: the close of a subshell (``pytest)``,
    ``make) 2>&1 | tail -5``). A ``$(...)`` is read whole, ended where `_mask` ends it."""
    out, depth, quote, i = [], 0, "", 0
    while i < len(text):
        ch, i = text[i], i + 1
        if quote:
            quote = "" if ch == quote else quote
        elif ch == "$" and text[i:i + 1] == "(":
            end = _substitution_end(text, i + 1, [])
            out.append(text[i - 1:end])
            i = end
            continue
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            if not depth:
                continue
            depth -= 1
        out.append(ch)
    return re.sub(r"\s+$", "", "".join(out))


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(_mask(clean(segment)))
    except ValueError:
        return clean(segment).split()


_DURATION = re.compile(r"^\d+(\.\d+)?[smhd]?$")
#: Options of a wrapper that take the next word as their value (`sudo -u bob`, `env -u FOO`).
_VALUE_OPTIONS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U",
             "--user", "--group", "--host", "--prompt", "--close-from", "--chdir", "--chroot",
             "--command-timeout", "--other-user"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "time": {"-f", "-o", "--format", "--output"},
    "uv": {"--with", "--python", "--project", "--directory", "--env-file", "-p", "-w", "--extra", "--group",
           "--package", "--with-requirements"},
    "nice": {"-n", "--adjustment"}, "timeout": {"-k", "-s", "--kill-after", "--signal"},
}


def _flags_end(words: list[str], start: int, value_options: set[str]) -> int:
    """The index of the first word after the options from ``start`` and their values."""
    n = start
    while n < len(words) and words[n].startswith("-"):
        n += 2 if words[n] in value_options else 1
    return n


def _wrapper_length(words: list[str]) -> int:
    """How many leading words only wrap the program (0: ``words[0]`` is the program)."""
    head = Path(words[0]).name
    if re.match(r"^\w+=", words[0]) or head in ("exec", "nohup", "builtin"):
        return 1
    if head in ("sudo", "env", "nice"):
        n = 1
        while n < len(words) and (words[n].startswith("-") or (head == "env" and re.match(r"^\w+=", words[n]))):
            n += 2 if words[n] in _VALUE_OPTIONS.get(head, ()) else 1
        return n
    if head == "command" and any(re.match(r"^-[pvV]*[vV]", w) for w in words[1:_flags_end(words, 1, set())]):
        return 0  # `command -v pytest` looks pytest up, it does not run it
    if head in ("time", "command"):
        return _flags_end(words, 1, _VALUE_OPTIONS.get(head, set()))
    if head == "timeout":
        n = 1
        while n < len(words) and words[n].startswith("-"):
            n += 2 if words[n] in _VALUE_OPTIONS["timeout"] else 1
        return n + (n < len(words) and bool(_DURATION.match(words[n])))
    if words[:2] == ["uv", "run"]:
        return _flags_end(words, 2, _VALUE_OPTIONS["uv"])
    if len(words) >= 3 and re.match(r"^python[\d.]*$", head) and words[1] == "-m":
        return 2
    return 0


def strip_wrappers(words: list[str]) -> list[str]:
    """``words`` past what only wraps the program: ``VAR=1``, ``sudo``, ``env``, ``time``, ``nohup``,
    ``nice -n 10``, ``timeout 300``, ``uv run``, ``python -m``."""
    words = list(words)
    while words and (n := _wrapper_length(words)):
        del words[:n]
    return words


def program(command: str) -> str:
    """The program a shell line runs: past ``cd x &&``, wrappers and compound-command syntax."""
    for seg in segments(command):
        words = strip_wrappers(_words(seg))
        if not words or words[0] in ("cd", "pushd", "source", ".", "export", "set", "[", "[["):
            continue
        return Path(words[0]).name
    return ""


def step_text(segment: str) -> str:
    """The command of a segment as the agent wrote it, without the compound-command syntax."""
    return clean(segment) or segment.strip()


_GROUP_OPENS = ("if", "while", "until", "for", "select", "{")
_GROUP_CLOSES = ("fi", "done", "}")
_GROUP_BEFORE = ("then", "do", "else", "elif", "!", "{", "(")


def _group_balance(seg: str) -> int:
    """Groups a segment closes (+1 each) less those it opens (-1 each): `fi`, `done`, `}` and an
    unopened `)` close; `if`, `while`, `until`, `for`, `select`, `{` and `(` open. A keyword counts
    where a command could start, so `echo fi` is no group."""
    words = tokens(seg)
    keywords = sum((w in _GROUP_CLOSES) - (w in _GROUP_OPENS)
                   for i, w in enumerate(words) if i == 0 or words[i - 1] in _GROUP_BEFORE)
    opens, closes = parens(seg)
    return keywords + closes - opens


def background_starts(parts: list[tuple[str, str]]) -> dict[int, int]:
    """Map each `&` to the beginning of its group or and/or list."""
    if not any(separator == "&" for _, separator in parts):
        return {}
    # A start must precede the same or a shallower group depth. Keep the latest
    # start at each increasing depth, discarding older, deeper candidates.
    depths: list[int] = []
    indices: list[int] = []
    depth = 0
    starts = {}
    for index, (segment, separator) in enumerate(parts):
        if index == 0 or parts[index - 1][1] not in ("&&", "||"):
            while depths and depths[-1] >= depth:
                depths.pop()
                indices.pop()
            depths.append(depth)
            indices.append(index)
        depth -= _group_balance(segment)
        if separator == "&":
            count = bisect_right(depths, depth)
            starts[index] = indices[count - 1] if count else index
    return starts


def written(segment: str) -> str:
    """The first file a shell command writes ("" for none); see `written_files`."""
    return next(iter(written_files(segment)), "")


def write_mode(segment: str) -> str:
    """How a shell command writes the file `written_files` names: ``"modify"`` changes what the file
    holds (`sed -i`, `perl -i`, `>>`, `tee -a`); ``"replace"`` writes the whole file (`>`, `tee`).
    The mode is read from the write that names the file, not from the whole command."""
    words = tokens(clean(segment))
    for stage in _stages(_write_words(segment, words)):
        stage = strip_wrappers(stage)
        if not _stage_writes(stage):
            continue
        in_place = _IN_PLACE.get(Path(stage[0]).name)
        if in_place and any(in_place.match(w) for w in stage[1:]):
            return "modify"
        return "modify" if stage[0] == "tee" and _tee_appends(stage[1:]) else "replace"
    redirects = _redirects(segment, words)
    return "modify" if redirects and redirects[0][1] in (">>", "&>>") else "replace"


def _tee_appends(args: list[str]) -> bool:
    for word in args:
        if word == "--":
            break
        if word == "--append" or (re.fullmatch(r"-[aip]+", word) and "a" in word):
            return True
    return False


def _stages(words: list[str]) -> list[list[str]]:
    """The words of each pipeline stage (`a | b` is two stages)."""
    stages: list[list[str]] = [[]]
    for w in words:
        stages.append([]) if w == "|" else stages[-1].append(w)
    return stages


def write_targets(segment: str) -> list[tuple[str, bool]]:
    """Pair each displayed path with whether shell expansion can change its identity."""
    paths = written_files(segment)
    if not any(ch in segment for ch in "$`*?[~{"):
        return [(path, False) for path in paths]
    marked = written_files(_mask(segment, mark_expansions=True))
    return [(path, i >= len(marked) or path != marked[i]) for i, path in enumerate(paths)]


def written_files(segment: str) -> list[str]:
    """The files a shell command writes, if it is one of the plain ways to write one."""
    words = tokens(clean(segment))
    for stage in _stages(_write_words(segment, words)):
        if files := _stage_writes(strip_wrappers(stage)):
            return files
    return [target for target, _ in _redirects(segment, words)][:1]


def _redirects(segment: str, words: list[str]) -> list[tuple[str, str]]:
    """The (target, operator) of each redirect that writes a file: not `/dev/null`, a fd duplicate, or
    a stream redirect such as `2>>err.log`."""
    found = []
    for i, w in enumerate(words[:-1]):
        if w in (">", ">>", ">|", "&>", "&>>", ">&") and not (i and _fd_redirect(segment, words[i - 1])):
            target = words[i + 1]
            if target in OPERATORS or target == "/dev/null" or (w == ">&" and (target == "-" or target.isdigit())):
                continue
            found.append((target, w))
    return found


def _stage_writes(stage: list[str]) -> list[str]:
    """The files an in-place edit (``sed -i f g``) or ``tee f`` writes, in one stage of a pipeline."""
    if not stage:
        return []
    in_place = _IN_PLACE.get(Path(stage[0]).name)
    if in_place and any(in_place.match(w) for w in stage[1:]):
        return edited_files(stage[1:])
    if stage[0] == "tee":
        return _tee_files(stage[1:])
    return []


def _write_words(segment: str, words: list[str]) -> list[str]:
    # A tee operand may follow a redirect. Its target and descriptor are not tee files.
    if "tee" in words and any(word in OPERATORS - {"|"} for word in words):
        return tokens(without_redirects(clean(segment)))
    return words


def _tee_files(args: list[str]) -> list[str]:
    files = []
    options = True
    for word in args:
        if word in OPERATORS or re.fullmatch(r"[<>|&();]+", word):
            break
        if options and word == "--":
            options = False
        elif not options or not word.startswith("-"):
            files.append(word)
    return files


def _fd_redirect(segment: str, prev: str) -> bool:
    """``2>`` / ``2>>`` (a digit glued to the operator) redirects another stream; ``echo 3 > f`` writes."""
    return prev.isdigit() and prev != "1" and re.search(rf"(?<!\S){prev}>", segment) is not None


def writes_file(program_name: str) -> bool:
    """Whether a program's saved output counts as an edit when it names a file (``cat > f``, not ``pytest > log``)."""
    return program_name in _SHELL_WRITERS
