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

import posixpath
import re
import shlex
from pathlib import Path

from dokimi.repos.shell_functions import FunctionDefinition, define, track_bodies
from dokimi.repos.shell_redirects import bare, may_fail_redirect, without_redirects
from dokimi.repos.shell_words import activates_virtualenv
from dokimi.text_spans import HEREDOC_WORD, HeredocPattern, quote_after

#: Separators between commands, and what each says about the status a call reports: ``a && b`` fails
#: as a whole when ``a`` does; after ``;``, a newline, ``||`` or ``&`` the status is a later command's.
HIDING = {";", "\n", "||", "&"}

_BLANKS = " \t\n(;&|"  # what a ``#`` may follow to start a comment
_TICK_COMMENT_END, _NEWLINE = re.compile(r"\\[`\\]|[\n`]"), re.compile(r"\n")  # a backslash escapes a backtick and a backslash in backticks
_OPERATORS = {"|", "||", "&&", ";", "&", ">", ">>", ">|", ">&", "<", "<<", "&>", "&>>", "(", ")"}
_SHELL_WRITERS = {"sed", "perl", "echo", "printf", "cat", "tee"}  # their output written to a file is an edit
_KEYWORDS = r"(?:if|then|else|elif|do|while|until|!|\{)"
_NO_COMMAND = re.compile(r"^(?:(?:for|select|fi|done|esac|in|function)\b|\}(?=[\s<>|&]|$))")
# `-i`, `-i.bak`, `-ni`, `--in-place`: the in-place flag by its tool's own option letters, so that
# `perl -Mstrict` is not an edit.
_IN_PLACE = {"sed": re.compile(r"^(-[nEsrzu]*i[^-\s]*|--in-place(=.*)?)$"),
             "perl": re.compile(r"^-[pnalw0-9]*i[^-\s]*$")}
_CASE_HEADER = re.compile(rf"^(?:(?:\(|{_KEYWORDS}(?=\s))\s*)*case\b.*?\bin\b\s*")  # `\(` not `\(+`: a run of `(` splits one way (#932)
_HEREDOC_DELIMITER = r"(?<!<)<<-?\s*" + HEREDOC_WORD  # not ``<<<``, a here-string
_HEREDOC = HeredocPattern(re.compile(_HEREDOC_DELIMITER + r"([^\n]*)\n.*?\n\s*\2\s*(?=\n|$)", re.S), re.compile(_HEREDOC_DELIMITER),
                          re.compile(r"^(.+)$", re.M), re.compile(_HEREDOC_DELIMITER + r"([^\n]*)\n.*", re.S), word=2, gap=1, quote=1)


class _Scan:
    """The state of the walk over a shell line: the quote open, the ``$(...)`` / ``((...))`` depth, a
    backtick, the ``[[`` depth."""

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
        elif ch == "$":
            self.depth += 1
            self.eat(2)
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
            j = _substitution_end(text, j + 2) - 1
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
    lex = shlex.shlex(_mask(segment), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""  # `$#` and `${#x}` are words; comments were already cut by split_commands
    try:
        return list(lex)
    except ValueError:
        return segment.split()


def _substitution_end(text: str, j: int) -> int:
    """Where the ``$(`` whose body starts at ``j`` ends: past the ``)`` that closes it. A ``#`` that starts a word,
    outside quotes and not escaped, comments out the rest of its line (up to the closing backtick of a backtick
    substitution opened inside), so its ``)`` is no closer."""
    d, quote, escaped, blank, tick, tick_d = 1, "", False, True, False, 0
    while j < len(text) and d:
        ch = text[j]
        if escaped:
            escaped, blank = False, blank and ch == "\n"  # a continued line leaves the word boundary as it was
            j += 1
            continue  # an escaped parenthesis is a word character
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote, blank = ("" if ch == quote else quote), False
            j += 1
            continue  # a parenthesis in a string is no closer
        elif ch == "$" and text[j + 1:j + 2] == "'":
            j, blank = _ansi_c_end(text, j), False
            continue
        elif ch in "'\"":
            quote, blank = ch, False  # mutation-ok[flip-bool]: the next character is read inside the quote and sets blank itself
        elif ch == "#" and blank and text[j + 1:j + 2] != ")":
            j = _comment_end(text, j, tick and d == tick_d)
            continue
        else:
            if ch == "`":
                tick_d = d
            tick = tick != (ch == "`")
            blank = ch in _BLANKS or (ch == "`" and tick)  # an opening backtick starts a word
        d += (ch == "(") - (ch == ")")
        j += 1
    return j


def _mask(text: str, *, mark_expansions: bool = False) -> str:
    """``text`` with each ``$(...)`` and backtick substitution replaced by one word, so its inner
    spaces, ``;`` and ``&&`` are not read as this command's."""
    out, i, depth, quote = [], 0, 0, ""
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'" and i + 1 < len(text):  # an escaped `$` or quote opens nothing
            out.append(text[i:i + 2])
            i += 2
            continue
        if mark_expansions and quote != "'" and ch in "$`":
            out.append("EXPANSION")
        if quote:
            quote = "" if ch == quote else quote
        elif ch == "$" and text[i + 1:i + 2] == "'":
            end = _ansi_c_end(text, i)
            out.append(text[i:end])
            i = end
            continue
        elif ch in "'\"" and not depth:
            quote = ch
        if not quote and ch == "$" and text[i + 1:i + 2] == "(":
            out.append("SUBST")
            i = _substitution_end(text, i + 2)
            continue
        if not quote and ch == "`":
            j = text.find("`", i + 1)
            j = len(text) - 1 if j < 0 else j
            out.append("SUBST")
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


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
    ``make) 2>&1 | tail -5``)."""
    out, depth, quote = [], 0, ""
    for ch in text:
        if quote:
            quote = "" if ch == quote else quote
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


def background_start(parts: list[tuple[str, str]], k: int) -> int:
    """The first command a trailing `&` after part ``k`` backgrounds: the group it closes (`{ ... }`,
    `( ... )`, `if ... fi`, `for ... done`) back to where it opens, and the `&&` / `||` list before
    it."""
    depth = 0
    for j in range(k, -1, -1):
        depth += _group_balance(parts[j][0])
        if depth <= 0 and (j == 0 or parts[j - 1][1] not in ("&&", "||")):
            return j
    return k



def write_directories(parts: list[tuple[str, str]], initial: str | None) -> tuple[list[str | None], str | None]:
    """Directories for file identity in a split call. A literal ``cd <path> &&`` anchors
    the remaining commands in its list. The ending directory is unknown if the call may have moved it.
    """
    functions: dict[str, frozenset[str]] = {}
    script = "\n".join(f"{segment}{separator}" for segment, separator in parts)
    dirs = _WriteDirectories(initial, functions, define(functions, script))
    backgrounds = {index: background_start(parts, index) for index, (_, sep) in enumerate(parts) if sep == "&"}
    starts = set(backgrounds.values())
    snapshots = {}
    out = []
    for index, (segment, separator) in enumerate(parts):
        if index in starts:
            snapshots[index] = dirs.snapshot()
        out.append(dirs.directory)
        dirs.step(segment, separator)
        if index in backgrounds:
            dirs.restore(snapshots[backgrounds[index]])
    return out, dirs.after()


class _WriteDirectories:
    def __init__(self, initial: str | None, functions: dict[str, frozenset[str]], movers: frozenset[str]) -> None:
        self.directory = initial
        self.moved = False
        self.cdpath = False
        self.previous = ""
        self.outer: list[tuple[str | None, bool, bool]] = []
        self.bodies: list[bool] = []
        self.definition = FunctionDefinition()
        self.functions = functions
        self.movers = movers

    def snapshot(self) -> tuple[str | None, bool, bool]:
        return self.directory, self.moved, self.cdpath

    def restore(self, state: tuple[str | None, bool, bool]) -> None:
        self.directory, self.moved, self.cdpath = state

    def step(self, segment: str, separator: str) -> None:
        syntax = bare(segment)
        opens, closes = parens(segment)
        if self.definition.contains(syntax, opens - closes):
            self.previous = separator
            return
        track_bodies(self.bodies, syntax)
        self.outer.extend([self.snapshot()] * opens)
        self.move(segment, separator)
        for _ in range(min(closes, len(self.outer))):
            self.restore(self.outer.pop())
        if self.moved and separator != "&&":
            self.directory = None
        self.previous = separator

    def move(self, segment: str, separator: str) -> None:
        words, prefix = _directory_words(segment, self.functions, self.movers)
        if words and separator != "&":
            anchors = separator == "&&" and self.previous != "||" and not self.bodies
            self.directory = _literal_cd(self.directory, words, segment,
                                         self.cdpath if prefix is None else prefix) if anchors else None
            self.moved = True
        elif separator != "&":
            self.track_cdpath(segment)

    def track_cdpath(self, segment: str) -> None:
        text = clean(segment)
        setting = _cdpath_setting(without_redirects(text).strip())
        if setting is None:
            return
        gated = self.previous in ("&&", "||") or bool(self.bodies) or may_fail_redirect(text)
        self.cdpath = setting or (gated and self.cdpath)

    def after(self) -> str | None:
        return None if self.moved else self.directory


_DIRECTORY_COMMANDS = {"cd", "pushd", "popd", "source", ".", "eval"}
_ASSIGNMENT = re.compile(r"(?P<name>[A-Za-z_][A-Za-z_0-9]*)(?P<append>\+)?=")
_LOCAL_CDPATH = re.compile(r"""(?::|':*'|":*")*+""")
_WORD_END = re.compile(r"[\s|&;<>()]")
_TIMED = re.compile(r"^time(?=\s|$)(?:\s+-p(?=\s|$))?(?:\s+--(?=\s|$))?\s*")


def _after_assignment_prefix(text: str) -> tuple[str, bool | None]:
    """Read the unquoted name and operator, then skip the value with shell quote scopes."""
    start = 0
    cdpath = None
    while assignment := _ASSIGNMENT.match(text, start):
        start = _assignment_value_end(text, assignment.end())
        if assignment.group("name") == "CDPATH":
            local = _LOCAL_CDPATH.fullmatch(text, assignment.end(), start) is not None
            cdpath = bool(assignment.group("append")) or not local
        while start < len(text) and text[start].isspace():
            start += 1
    return text[start:], cdpath


def _assignment_value_end(text: str, start: int) -> int:
    scope = ""
    while end := _WORD_END.search(text, start):
        scope, start = quote_after(text, start, end.start(), scope)
        if start > end.start():
            continue
        if not scope and start == end.start():
            return start
        scope, start = quote_after(text, start, end.end(), scope)
    return len(text)


def _directory_words(segment: str, functions: dict[str, frozenset[str]],
                     movers: frozenset[str]) -> tuple[list[str], bool | None]:
    text = clean(segment)
    timed = _TIMED.match(text)
    suffix = text[timed.end():] if timed else text
    command, cdpath = _after_assignment_prefix(suffix)
    words = tokens(command)
    if "|" in words:
        return [], None
    if words and words[0] in functions:
        return (["function"] if words[0] in movers or words[0] in _DIRECTORY_COMMANDS else []), cdpath
    if words[:1] in (["builtin"], ["command"]):
        offset = 2 if words[1:2] in (["--"], ["-p"]) else 1
        words = words[offset:]
    if words and words[0] in _DIRECTORY_COMMANDS and not activates_virtualenv(words[0], words[1:], literal=True):
        return words, cdpath
    return [], cdpath



def _cdpath_setting(text: str) -> bool | None:
    """Whether a standalone assignment, export or unset leaves a directory search."""
    rest, prefix = _after_assignment_prefix(text)
    if not rest:
        return prefix
    if match := re.match(r"^export[ \t]+", rest):
        return _exported_cdpath(rest[match.end():])
    words = tokens(rest)
    if words[:1] == ["unset"] and "CDPATH" in words[1:] and not any(word.startswith("-") for word in words[1:]):
        return False
    return None


def _exported_cdpath(operands: str) -> bool | None:
    # Each operand is one shell word, even when its value holds quoted or substituted spaces.
    setting = None
    while operands:
        end = _assignment_value_end(operands, 0)
        if not end:
            break
        word, operands = operands[:end], operands[end:].lstrip()
        if value := _exported_assignment(word):
            _, setting = _after_assignment_prefix(value)
    return setting


def _exported_assignment(word: str) -> str:
    # Export accepts a NAME=value argument after quote removal, even when its name was quoted.
    if word.startswith(("CDPATH=", "CDPATH+=")):
        return word
    words = tokens(word)
    if words and words[0].startswith(("CDPATH=", "CDPATH+=")):
        return words[0].split("=", 1)[0] + "=nonliteral"
    return ""

def _literal_cd(directory: str | None, words: list[str], segment: str, cdpath: bool) -> str | None:
    if words[:1] != ["cd"] or re.match(r"^\s*!\s", segment):
        return None
    args = words[2:] if words[1:2] == ["--"] else words[1:]
    if len(args) != 1 or not args[0] or args[0].startswith(("-", "~")):
        return None
    target = args[0]
    if cdpath and not posixpath.isabs(target) and target.split("/", 1)[0] not in (".", ".."):
        return None
    if any(char in segment for char in "$`*?[]{}<>") or (directory is None and not posixpath.isabs(target)):
        return None
    return posixpath.normpath(posixpath.join(directory or "", target))


def written(segment: str) -> str:
    """The first file a shell command writes ("" for none); see `written_files`."""
    return next(iter(written_files(segment)), "")


def write_mode(segment: str) -> str:
    """How a shell command writes the file `written_files` names: ``"modify"`` changes what the file
    holds (`sed -i`, `perl -i`, `>>`, `tee -a`); ``"replace"`` writes the whole file (`>`, `tee`).
    The mode is read from the write that names the file, not from the whole command."""
    words = tokens(clean(segment))
    for stage in _stages(words):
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
    if "$" not in segment and "`" not in segment:
        return [(path, False) for path in paths]
    marked = written_files(_mask(segment, mark_expansions=True))
    return [(path, i >= len(marked) or path != marked[i]) for i, path in enumerate(paths)]


def written_files(segment: str) -> list[str]:
    """The files a shell command writes, if it is one of the plain ways to write one."""
    words = tokens(clean(segment))
    for stage in _stages(words):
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
            if target in _OPERATORS or target == "/dev/null" or (w == ">&" and (target == "-" or target.isdigit())):
                continue
            found.append((target, w))
    return found


def _stage_writes(stage: list[str]) -> list[str]:
    """The files an in-place edit (``sed -i f g``) or ``tee f`` writes, in one stage of a pipeline."""
    if not stage:
        return []
    in_place = _IN_PLACE.get(Path(stage[0]).name)
    if in_place and any(in_place.match(w) for w in stage[1:]):
        return _edited_files(stage[1:])
    if stage[0] == "tee":
        rest = [x for x in stage[1:] if not x.startswith("-")]
        if rest and rest[0] not in _OPERATORS:
            return [rest[0]]
    return []


_SCRIPT_OPTIONS = {"-e", "-f", "--expression", "--file"}
#: A script given in the same word as its option: `-es/a/b/`, `-fa.sed`, `--expression=s/a/b/`.
_SCRIPT_ATTACHED = re.compile(r"^(?:--expression=|--file=|-[nEsrzu]*[ef]\S)")


def _edited_files(args: list[str]) -> list[str]:
    """The files named after an in-place edit's options. Its script is the first word unless `-e` / `-f`
    gives one, and is not a file; a digit before a redirect is a stream number, not a file. An empty
    word is the BSD `sed -i ''` suffix."""
    files, script_given, i = [], False, 0
    while i < len(args) and args[i] not in _OPERATORS:
        w = args[i]
        if w in _SCRIPT_OPTIONS:
            script_given, i = True, i + 2
            continue
        if _SCRIPT_ATTACHED.match(w):
            script_given, i = True, i + 1
            continue
        if not w or w.startswith("-") or (w.isdigit() and i + 1 < len(args) and args[i + 1] in _OPERATORS):
            i += 1
            continue
        files.append(w)
        i += 1
    return files if script_given else files[1:]


def _fd_redirect(segment: str, prev: str) -> bool:
    """``2>`` / ``2>>`` (a digit glued to the operator) redirects another stream; ``echo 3 > f`` writes."""
    return prev.isdigit() and prev != "1" and re.search(rf"(?<!\S){prev}>", segment) is not None


def writes_file(program_name: str) -> bool:
    """Whether a program's saved output counts as an edit when it names a file (``cat > f``, not ``pytest > log``)."""
    return program_name in _SHELL_WRITERS
