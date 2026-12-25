# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Recognize sed options and script commands that print or write files."""

from __future__ import annotations

import re

_PRINT_ONLY = re.compile(r"\s*(?:(?:\d+|\$)(?:\s*,\s*(?:\d+|\$))?\s*)?p\s*")  # ``p``, ``5p``, ``1,80p``, ``$p``: prints, writes nothing
_COMMAND_START = re.compile(r"[\s;{}]*")
_ADDRESS = re.compile(r"[ \t]*(?:\d+(?:~\d+)?|\$|(?P<delimiter>/|\\[^\n])|[+~]\d+)")
_ADDRESS_SUFFIX = re.compile(r"[IM]*[ \t]*")
_COMMAND = re.compile(r"[ \t]*!?[ \t]*(?P<command>[^\n])")
_SUBSTITUTE_FLAGS = re.compile(r"[0-9gpiImMe \t]*")
_BRACKET_PART = re.compile(r"\[:[^:\]]*:\]|\[\.[^.\]]*\.\]|\[=[^=\]]*=\]|\]")
_COMMAND_END = re.compile(r"\\[\s\S]|[;\n}]")
_LINE_END = re.compile(r"\\[\s\S]|\n")


class _SedScan:
    """What the options of a ``sed`` command line say: ``-n`` (quiet), the scripts given by ``-e`` / ``--expression``,
    a script file (``-f`` / ``--file``, not read here), an in-place edit, and which option takes the next word."""

    def __init__(self) -> None:
        self.quiet = self.in_place = self.script_file = False
        self.scripts: list[str] = []
        self.takes = ""  # the option whose value is the next word: "e", "f", "l" (line length), or "" for none

    def add(self, kind: str, value: str) -> None:
        if kind == "e":
            self.scripts.append(value)
        elif kind == "f":
            self.script_file = True

    def long(self, a: str) -> None:
        name, eq, value = a.partition("=")
        if name == "--in-place":
            self.in_place = True
        self.quiet |= name in ("--quiet", "--silent")
        kind = {"--expression": "e", "--file": "f", "--line-length": "l"}.get(name, "")
        if kind and eq:
            self.add(kind, value)
        elif kind:
            self.takes = kind  # the value is the next word

    def short(self, a: str) -> None:
        """A cluster of short options: -n, -ne, -nE, -i.bak, -e1p."""
        for i, c in enumerate(a[1:], 1):
            if c == "i":
                self.in_place = True
                return
            self.quiet |= c == "n"
            if c in "efl":
                if i < len(a) - 1:  # attached: -e1p
                    self.add(c, a[i + 1:])
                else:
                    self.takes = c  # the value is the next word
                return


def sed_files(args: list[str]) -> list[str]:
    """Files of ``sed -n <script> files``, for a script that only prints (``p`` with line addresses). Nothing for an
    in-place edit, a run without ``-n``, a script file (not read), or any other script (``d``, ``w``, ``s``...)."""
    scan = _SedScan()
    positional = _sed_positional(scan, args)
    if positional is None or not scan.quiet or scan.script_file:
        return []
    scripts, files = (scan.scripts, positional) if scan.scripts else (positional[:1], positional[1:])
    if not all(_print_only(script) for script in scripts):
        return []  # not a print-only script: its files are not read as printed
    return [f for f in files if f != "-"]  # `-` is stdin: the script still counts it as a position


def sed_scripts(args: list[str]) -> tuple[bool, list[str]]:
    """Whether sed edits in place and the scripts written directly in its arguments."""
    scan = _SedScan()
    positional = _sed_positional(scan, args)
    if positional is None:
        return True, []
    if scan.scripts or scan.script_file:
        return False, scan.scripts
    return False, positional[:1]


def sed_script_writes(script: str) -> bool:
    """Whether a literal sed script has a write command or a substitution with a write flag."""
    at = 0
    while at < len(script) and (start := _COMMAND_START.match(script, at)):
        command = _COMMAND.match(script, _after_addresses(script, start.end()))
        if command is None:
            break
        opcode, at = command["command"], command.end()
        if opcode in "wW":
            return True
        if opcode in "sy":
            at = _after_replacement(script, at, regex=opcode == "s")
            flags = _SUBSTITUTE_FLAGS.match(script, at)
            if opcode == "s" and flags and script.startswith("w", flags.end()):
                return True
        if opcode == "#":
            at = script.find("\n", at)
            if at < 0:
                break
        elif opcode not in "{}":
            at = _after_command(script, at, line=opcode in "aceirR")
    return False


def _after_addresses(script: str, at: int) -> int:
    address = _ADDRESS.match(script, at)
    if address is None:
        return at
    at = _address_end(script, address)
    if script.startswith(",", at) and (second := _ADDRESS.match(script, at + 1)):
        return _address_end(script, second)
    return at


def _address_end(script: str, address: re.Match[str]) -> int:
    at = address.end()
    if delimiter := address["delimiter"]:
        at = _after_delimiter(script, at, delimiter[-1], regex=True)
    suffix = _ADDRESS_SUFFIX.match(script, at)
    return suffix.end() if suffix else at


def _after_delimiter(script: str, at: int, delimiter: str, *, regex: bool = False) -> int:
    while at < len(script):
        char = script[at]
        if char == delimiter:
            return at + 1
        if regex and char == "[":
            at = _after_bracket(script, at + 1)
            continue
        at += 2 if char == "\\" else 1
    return len(script)


def _after_bracket(script: str, at: int) -> int:
    at += script.startswith("^", at)
    at += script.startswith("]", at)  # a leading ] is literal
    for part in _BRACKET_PART.finditer(script, at):
        if part.group() == "]":
            return part.end()
    return len(script)


def _after_replacement(script: str, at: int, *, regex: bool) -> int:
    if at == len(script):
        return at
    delimiter = script[at]
    pattern_end = _after_delimiter(script, at + 1, delimiter, regex=regex)
    return _after_delimiter(script, pattern_end, delimiter)


def _after_command(script: str, at: int, *, line: bool) -> int:
    for mark in (_LINE_END if line else _COMMAND_END).finditer(script, at):
        if not mark.group().startswith("\\"):
            return mark.end()
    return len(script)


def _sed_positional(scan: _SedScan, args: list[str]) -> list[str] | None:
    """The operands of a sed command line, its options read into ``scan``; None for an in-place edit."""
    ended = False
    positional: list[str] = []
    for a in args:
        if scan.takes:
            scan.add(scan.takes, a)
            scan.takes = ""
        elif ended or not a.startswith("-") or a == "-":
            positional.append(a)
        elif a == "--":
            ended = True
        elif a.startswith("--"):
            scan.long(a)
        else:
            scan.short(a)
        if scan.in_place:
            return None
    return positional


def _print_only(script: str) -> bool:
    return all(not piece.strip() or _PRINT_ONLY.fullmatch(piece) for piece in re.split(r"[;\n]", script))
