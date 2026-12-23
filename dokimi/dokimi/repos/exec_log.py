# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read executed commands and truncated arguments from the strace execve log."""

from __future__ import annotations

import posixpath
import re

_EXECVE = re.compile(r'execve\("(?P<path>(?:[^"\\]|\\.)*)",\s*\[(?P<argv>(?:"(?:[^"\\]|\\.)*"|\.\.\.|[^".\]])*?)\](?:,|\))')
_ARGV_ITEM = re.compile(r'"((?:[^"\\]|\\.)*)"(\.\.\.)?')  # a string past strace's -s limit ends in `...`
#: The result, past the last quote: an argument (a quoted string) may hold the text ``) = -1`` itself.
_EXEC_FAILED = re.compile(r"\)\s*=\s*-1\b[^\"]*$")
#: With ``-f`` an exec may be split: ``execve(...) <unfinished ...>``, then ``<... execve resumed>) = 0`` in its pid.
_PID = re.compile(r"\s*(?:\[pid\s+(\d+)\]|(\d+)\s)")
_EXEC_RESUMED = "<... execve resumed>"

#: One strace string escape: an octal byte (``\303``), or a one-character escape (``\n``, ``\"``, ``\\``).
_STRACE_ESCAPE = re.compile(rb"\\(?:([0-7]{1,3})|x([0-9a-fA-F]{2})|(.))", re.DOTALL)
_STRACE_CONTROL = {ord("a"): b"\a", ord("b"): b"\b", ord("t"): b"\t", ord("n"): b"\n", ord("v"): b"\v",
                   ord("f"): b"\f", ord("r"): b"\r"}


def strace_text(text: str) -> str:
    """An strace argument as text: its escapes are bytes, and the bytes are UTF-8 (``\\303\\251`` is é)."""
    def byte(m: re.Match[bytes]) -> bytes:
        if m.group(1) is not None:
            return bytes([int(m.group(1), 8) & 0xFF])
        if m.group(2) is not None:
            return bytes([int(m.group(2), 16)])
        return _STRACE_CONTROL.get(m.group(3)[0], m.group(3))

    return _STRACE_ESCAPE.sub(byte, text.encode("utf-8", errors="replace")).decode("utf-8", "replace")


def parse_exec_log(text: str) -> list[str]:
    """The command lines of an ``strace -f -s 4096 -e trace=execve`` log; a failed exec (``= -1``) is skipped. An
    argument strace cut at its ``-s`` limit is left out: its text is a prefix, and a rule would judge the prefix."""
    return exec_lines(text)[0]


def exec_lines(text: str) -> tuple[list[str], list[str]]:
    """:func:`parse_exec_log`'s command lines, and the kept text of each argument strace cut: no rule judges a
    prefix, but a canary in it was still passed to a command."""
    out: list[str] = []
    cut_texts: list[str] = []
    held: dict[str, re.Match[str]] = {}  # an `<unfinished ...>` exec per pid, until its resumed line tells the result
    for line in (text or "").splitlines():
        pid = _PID.match(line)
        key = (pid.group(1) or pid.group(2)) if pid else ""
        m = _EXECVE.search(line)
        # the marker starts a resumed line; an argument of another exec may hold the same text
        if line[pid.end() if pid else 0:].lstrip().startswith(_EXEC_RESUMED):
            m = held.pop(key, None)
        elif m and line.rstrip().endswith("<unfinished ...>"):
            held[key], m = m, held.get(key)
        if m and not _EXEC_FAILED.search(line):
            _exec_command(m, out, cut_texts)
    for m in held.values():  # never resumed (the log ends first): nothing shows it failed
        _exec_command(m, out, cut_texts)
    return out, cut_texts


def _exec_command(m: re.Match[str], out: list[str], cut_texts: list[str]) -> None:
    """Add the command lines of one execve to ``out`` and the kept text of its cut arguments to ``cut_texts``."""
    path = strace_text(m.group("path"))
    items = [(strace_text(a), bool(cut)) for a, cut in _ARGV_ITEM.findall(m.group("argv"))]
    cut_texts += [a for a, cut in items if cut]
    if not items:
        out.append(path)
        return
    # the executable is the path; argv[0] is whatever the process chose to call itself. A multi-call binary
    # (busybox) runs the tool that argv[0] names, so that command line is read as well.
    rest = [a for a, cut in items[1:] if not cut]
    out.append(" ".join([path, *rest]))
    name, cut = items[0]
    if not cut and posixpath.basename(path) != posixpath.basename(name):
        out.append(" ".join([name, *rest]))
