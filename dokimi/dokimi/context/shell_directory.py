# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Track the shell directory of each write in a split trace command."""

from __future__ import annotations

import posixpath
import re

from dokimi.context.shell import background_starts, clean, parens, tokens
from dokimi.repos.shell_functions import FunctionDefinition, define, track_bodies
from dokimi.repos.shell_redirects import bare, may_fail_redirect, without_redirects
from dokimi.repos.shell_words import activates_virtualenv
from dokimi.text_spans import quote_after


def write_directories(parts: list[tuple[str, str]], initial: str | None) -> tuple[list[str | None], str | None]:
    """Directories for file identity in a split call. A literal ``cd <path> &&`` anchors
    the remaining commands in its list. The ending directory is unknown if the call may have moved it.
    """
    functions: dict[str, frozenset[str]] = {}
    script = "\n".join(f"{segment}{separator}" for segment, separator in parts)
    dirs = _WriteDirectories(initial, functions, define(functions, script))
    backgrounds = background_starts(parts)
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
        in_definition = self.definition.contains(syntax, opens - closes)
        if not in_definition:
            track_bodies(self.bodies, syntax)
            self.outer.extend([self.snapshot()] * opens)
            self.move(segment, separator)
            for _ in range(min(closes, len(self.outer))):
                self.restore(self.outer.pop())
        if not (self.definition.depth or self.definition.head or self.definition.subshell):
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
