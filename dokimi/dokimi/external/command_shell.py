# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Find executable text in shell examples and track directory changes for local commands."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

# A pipe may cross a continued line and invoke a command through sudo or env. ``||`` is not a pipe.
PIPE_TO = (
    r"\|&?(?!\|)(?:[ \t]|\r?\n|\\\r?\n)*"
    r"(?:sudo[ \t]+(?:-[\w-]+(?:[ \t]+[\w.:][\w.:-]*)?[ \t]+)*)?(?:env[ \t]+)?(?:/(?:[\w.-]+/)*)?"
)

# ``echo`` or ``printf`` at the start of a command, after control keywords, ``command``/``builtin``/``exec`` and
# ``NAME=value`` assignments (``then echo "..."``, ``LC_ALL=C printf ...``)
_ASSIGNMENT = r"""[A-Za-z_]\w*=(?:'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*"|[^\s;&|()'"`\0\x01])*"""
_COMMAND_WRAPPER = r"(?:command|builtin)(?:[ \t]+--)?"
ECHO_COMMAND = re.compile(
    rf"[ \t]*(?:(?:if|then|else|elif|do|while|until|time|!|\{{|{_COMMAND_WRAPPER}|exec|{_ASSIGNMENT})"
    r"[ \t]+)*(?:echo|printf)(?![\w.-])")
# ``|`` at the end of a command that feeds a shell: what the command printed is run
PIPED_SHELL = re.compile(PIPE_TO + r"(?:(?:ba|z|da|k)?sh|fish)(?![\w.-])")

MAX_NESTING = 50  # substitutions entered inside one another; deeper ones are stepped over, so the stack stays bounded
BLOCK_END = "\0"
SPAN_END = "\x01"  # ends quote tracking but keeps the directory for the next span of the same sentence
CODE_BOUNDARIES = (BLOCK_END, SPAN_END)

# Skip quoted arguments, escaped characters and comments before recognising a directory-changing command.
_DIR_CHANGE = re.compile(
    r"""\\[^\0\x01]|'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*"|(?:^|(?<=[\s;&|(\0\x01]))\#[^\n\0\x01]*|"""
    r"(?P<block>\0)|(?:^|(?<=[\n;&|(\0\x01]))[ \t]*"
    rf"(?:(?:{_COMMAND_WRAPPER}|if|elif|then|else|while|until|do|time|!|\{{|{_ASSIGNMENT})[ \t]+)*"
    r"(?P<change>cd|pushd|popd)(?=$|[\s;&|)\0\x01])"
)


_SHELL_QUOTED = r"""(?:'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*")"""
_SHELL_OPTION_VALUE = rf"""(?:{_SHELL_QUOTED}|[^\s;&|()'"`\0\x01]+)"""
SHELL_SCRIPT = re.compile(
    r"(?:^|(?<=[\s;&|(\0\x01/]))(?:(?:ba|z|da|k)?sh|fish)[ \t]+"
    rf"(?:(?:--(?:init-file|rcfile)|-(?![A-Za-z]*c)[A-Za-z]*[oO])[ \t]+{_SHELL_OPTION_VALUE}[ \t]+"
    r"|--(?!(?:init-file|rcfile)[ \t])[A-Za-z][A-Za-z-]*[ \t]+"
    r"|-(?![A-Za-z]*c)(?![A-Za-z]*[oO][ \t])[A-Za-z]+[ \t]+)*"
    r"""-(?=[A-Za-z]*c)[A-Za-z]+[ \t]+(?:--[ \t]+)?(?P<script>'[^'\0\x01]*'|"(?:\\[^\0\x01]|[^"\\\0\x01])*")"""
)


def _blank(mask: list[str], pieces: Sequence[tuple[int, ...]]) -> None:
    for start, end, *_ in pieces:
        for k in range(start, end):
            if mask[k] != "\n" and mask[k] not in CODE_BOUNDARIES:
                mask[k] = " "


@dataclass
class ShellScan:
    substitutions: dict[int, tuple[int, list[tuple[int, ...]]]] = field(default_factory=dict)
    piped_text: list[tuple[int, int]] = field(default_factory=list)


def _quoted(code: str, i: int, scan: ShellScan, level: int) -> tuple[int, list[tuple[int, int]], list[tuple[int, ...]]]:
    """The index of the quote that closes the string opened at ``i``, the ``(start, end)`` of its text, less any
    command substitution in it (that runs), and the pieces that substitution's own echoes print; ``-1`` when it
    never closes in its own block or span: not a string."""
    quote, j, seg, pieces, inner = code[i], i + 1, i + 1, [], []
    while j < len(code) and code[j] != quote and code[j] not in CODE_BOUNDARIES:
        if quote == '"' and (code[j] == "`" or code.startswith("$(", j)):
            pieces.append((seg, j))
            j, printed = _substitution(code, j, scan, level)
            seg = j
            inner += printed
        else:
            j += 2 if quote == '"' and code[j] == "\\" and code[j + 1:j + 2] not in CODE_BOUNDARIES else 1
    if j >= len(code) or code[j] in CODE_BOUNDARIES:
        return -1, [], []
    return j, pieces + [(seg, j)], inner


def _substitution(code: str, i: int, scan: ShellScan, level: int) -> tuple[int, list[tuple[int, ...]]]:
    """The index after the ``$(...)`` or backtick substitution opened at ``i``, and the text its ``echo`` and
    ``printf`` commands print; its commands are scanned too. The text is returned, not blanked: it is the output
    of the command around the substitution, which a pipe to a shell may run.

    The scan records where each substitution ended, so one that a string failing to close makes it meet again is
    not scanned again. Past :data:`MAX_NESTING` levels an opener is stepped over, not entered."""
    stop, skip = (")", 2) if code[i] == "$" else ("`", 1)
    if i in scan.substitutions:
        return scan.substitutions[i]
    if level >= MAX_NESTING:
        return i + skip, []
    printed: list[tuple[int, ...]] = []
    end = _commands(code, printed, i + skip, stop, scan, level + 1)
    result = (end + 1 if end < len(code) and code[end] == stop else end), printed
    scan.substitutions[i] = result
    return result


# marks an echo whose stdout is redirected; a piece with a third item is blanked even when the command feeds a shell
REDIRECTED = (-1, -1)
# marks an echo whose stderr already goes where its stdout goes (``2>&1``): a later ``>&2`` leaves stdout where it was
ERR_TO_OUT = (-2, -2)


def _flush(out, echo: list, piped: bool, scan: ShellScan) -> None:
    """Add the text of a finished echo to ``out``. Piped to a shell, its text is kept (it runs), unless its stdout
    is redirected or it is already marked as printed by a command inside it."""
    pieces = [piece for piece in echo if piece not in (REDIRECTED, ERR_TO_OUT)]
    if REDIRECTED in echo:
        out += [(start, end, True) for start, end, *_ in pieces]
    elif piped:
        scan.piped_text.extend((piece[0], piece[1]) for piece in pieces if len(piece) == 2)
        out += [piece for piece in pieces if len(piece) == 3]
    else:
        out += pieces


def _dup_of(code: str, i: int, fd: str) -> bool:
    """Whether the ``>`` at ``i`` is ``>&<fd>`` for exactly that descriptor (``>&10`` is descriptor 10)."""
    return code.startswith("&" + fd, i + 1) and not code[i + 3:i + 4].isdigit()


def _stdout_redirected(code: str, i: int) -> bool:
    """Whether the ``>`` at ``i`` opens a redirection of stdout to something other than stdout: not the second ``>`` of
    ``>>``, not ``2>``/``2>>`` (a descriptor other than 1), not ``>&1``."""
    return code[i] == ">" and code[i - 1] not in ">023456789" and not _dup_of(code, i, "1")


def _other(code, i, start, echo):
    """Step over the character at ``i`` (and what it escapes), or over a comment: its quotes and substitutions are
    not shell syntax, so it runs to the end of the line, and after an ``echo`` it is text that is not run.
    Returns ``(start, index, echo)``."""
    if code[i] == "#" and (i == 0 or code[i - 1] in " \t\n;&|()"):
        end = i
        while end < len(code) and code[end] != "\n" and code[end] not in CODE_BOUNDARIES:
            end += 1
        return False, end, echo if echo is None else echo + [(i, end, True)]  # a comment never runs, even piped
    before = code[i - 2:i - 1]
    stderr = code[i] == ">" and code[i - 1] == "2" and (before == "" or before in " \t\n;&|()")  # a standalone ``2>``
    if echo is not None and stderr and _dup_of(code, i, "1"):
        echo = echo + [ERR_TO_OUT] if ERR_TO_OUT not in echo else echo
    elif echo is not None and stderr and ERR_TO_OUT in echo and not _dup_of(code, i, "2"):
        echo = [piece for piece in echo if piece != ERR_TO_OUT]  # stderr goes elsewhere now: ``2>&1 2>f >&2`` (``2>&2`` changes nothing)
    elif echo is not None and REDIRECTED not in echo and _stdout_redirected(code, i):
        if not (ERR_TO_OUT in echo and _dup_of(code, i, "2")):  # ``2>&1 >&2``: stdout is still the pipe
            echo = echo + [REDIRECTED]  # stdout goes to a file or another descriptor: nothing reaches a pipe
    escaped = code[i] == "\\" and code[i + 1:i + 2] not in CODE_BOUNDARIES
    return start and code[i] in " \t", i + (2 if escaped else 1), echo


def _in_redirection(code: str, i: int) -> bool:
    return code[i - 1:i] in (">", "<") or code[i + 1:i + 2] == ">"


def _paren_depth(depth: int, c: str) -> int:
    return depth + 1 if c == "(" else max(depth - 1, 0) if c == ")" else depth


def _collect(echo, out, text, printed) -> None:
    """The ``text`` of a string belongs to the echo being read, if any; what a substitution in it printed does too,
    and otherwise is printed outright."""
    if echo is not None:
        echo += text + printed
    else:
        out += printed


def _commands(code: str, out: list[tuple[int, ...]], i: int, stop: str, scan: ShellScan, level: int) -> int:
    """Add to ``out`` the quoted text of each ``echo`` or ``printf`` from ``i`` to the ``stop`` that ends the list
    (or a block end): the text is printed, not run, unless the command feeds a shell. A substitution in it runs.
    Returns the index where it stopped."""
    depth, start = 0, True
    echo: list[tuple[int, int]] | None = None  # the text pieces of the echo or printf being read
    while i < len(code) and code[i] not in CODE_BOUNDARIES and not (code[i] == stop and depth == 0):
        c = code[i]
        blank = c in " \t"  # the match at the run's first non-blank ends where one from a blank would: blanks are not tried
        # mutation-ok[drop-clause]: ``start`` is False for as long as an echo is read, so ``echo is None`` holds whenever ``start`` does
        match = ECHO_COMMAND.match(code, i) if start and echo is None and not blank else None
        if match:
            echo, start, i = [], False, match.end()
        elif c in "'\"" and (quoted := _quoted(code, i, scan, level))[0] >= 0:
            _collect(echo, out, quoted[1], quoted[2])
            start, i = False, quoted[0] + 1
        elif c == "`" or code.startswith("$(", i):
            i, printed = _substitution(code, i, scan, level)
            _collect(echo, out, [], printed)
            start = False
        elif c == "&" and _in_redirection(code, i):
            i += 1  # a redirection (``>&2``, ``&>f``), not a separator
        elif c in ";&|\n()":
            if echo:
                _flush(out, echo, c == "|" and PIPED_SHELL.match(code, i) is not None, scan)
            echo, start, i = None, True, i + 1
            depth = _paren_depth(depth, c)
        else:
            start, i, echo = _other(code, i, start, echo)
    if echo:
        _flush(out, echo, False, scan)
    return i


def without_printed(code: str, scan: ShellScan) -> str:
    """Blank displayed text and record executable text from shell pipelines and substitutions."""
    mask, i = list(code), 0
    printed: list[tuple[int, ...]] = []
    while i < len(code):
        i = _commands(code, printed, i, "", scan, 0) + 1
    _blank(mask, printed)
    return "".join(mask)


def directory_changes(code: str, scan: ShellScan) -> Iterator[tuple[int, str]]:
    """Directory changes and subshell boundaries in source order.

    The outer scan skips quoted arguments. Scan the executable text of command substitutions
    too, with the scanner's existing nesting cap. A subshell inherits and restores its parent's directory.
    """
    changes = {(match.start(match.lastgroup), match.lastgroup) for match in _DIR_CHANGE.finditer(code)
               if match.lastgroup is not None}
    for start, (end, _) in scan.substitutions.items():
        dollar = code[start] == "$"
        body_start = start + (2 if dollar else 1)
        if not (body_start + 1 < end <= len(code)) or code[end - 1] != (")" if dollar else "`"):
            continue
        changes.add((body_start, "enter"))
        changes.add((end - 1, "leave"))
        changes.update((body_start + match.start("change"), "change")
                       for match in _DIR_CHANGE.finditer(code[body_start:end - 1]) if match.lastgroup == "change")
    yield from sorted(changes, key=lambda event: (event[0], event[1] != "enter"))
