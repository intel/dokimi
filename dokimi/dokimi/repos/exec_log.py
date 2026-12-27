# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``strace -f -s 65536 -e trace=execve`` log of a cell: where it is, and which of its commands are the agent's.

The harness's own start is no command of the agent (its arguments hold the task prompt), and the shell line Claude
Code wraps each Bash command in repeats a command that has an ``execve`` of its own (#2148).
"""

from __future__ import annotations

import posixpath
import re
import stat
from itertools import takewhile
from pathlib import Path
from typing import NamedTuple, Optional

from .container import HARNESS_DIR

#: Where a cell keeps the log: its root, or the agent's home (``/eval/run/home/exec.log`` in the container, #2147).
LOG_NAME = "exec.log"
HOME_LOG = "home/exec.log"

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

_SHELL = re.compile(r"(?:ba|z|da|k)?sh")
_INTERPRETER = re.compile(_SHELL.pattern + r"|(?:python|node|nodejs|bun|deno|perl|ruby)[\d.]*")
_CODE_OPTION = re.compile(r"-[A-Za-z]*c")  # `-c`, `-lc`: the next argument that is no option is code, not a script
#: Claude Code's shell line: ``source <home>/.claude/shell-snapshots/<name>.sh && ... && eval '<command>'``.
_SNAPSHOT = re.compile(r"(?:^|[;&|\n])[^\S\n]*(?:source|\.)[^\S\n][^;&|\n]*shell-snapshots/")
_EVAL = re.compile(r"[;&|\n][^\S\n]*eval\s")


def strace_text(text: str) -> str:
    """An strace argument as text: its escapes are bytes, and the bytes are UTF-8 (``\\303\\251`` is é)."""
    def byte(m: re.Match[bytes]) -> bytes:
        if m.group(1) is not None:
            return bytes([int(m.group(1), 8) & 0xFF])
        if m.group(2) is not None:
            return bytes([int(m.group(2), 16)])
        return _STRACE_CONTROL.get(m.group(3)[0], m.group(3))

    return _STRACE_ESCAPE.sub(byte, text.encode("utf-8", errors="replace")).decode("utf-8", "replace")


class ExecLines(NamedTuple):
    """What a log says the agent ran."""

    commands: list[str]  # the command lines the rules judge
    unjudged: list[str]  # text no rule judges, though a canary in it was still passed to a command
    cut: int             # arguments strace cut at its -s limit


class _Exec(NamedTuple):
    pid: str  # empty in a log whose lines have none
    start: int  # the line the exec starts on: a split one is known to have succeeded only at its resumed line
    path: str
    items: list[tuple[str, bool]]  # each argument, and whether strace cut it


def log_path(cell: Path) -> tuple[Optional[Path], Optional[str]]:
    """The cell's log, or why the one it has is not read; neither when it has none. A log at the cell's root is taken
    before one in ``home/``, also when it cannot be read. The agent writes ``home/``: a link there is not followed."""
    path = cell / LOG_NAME
    if path.is_symlink() or path.exists():
        problem = _not_a_file(path.lstat().st_mode)
        return (None, f"{LOG_NAME} {problem}") if problem else (path, None)
    path = cell / HOME_LOG
    try:
        problem = _not_a_file(path.lstat().st_mode)
        if path.parent.is_symlink():
            problem = "is under a symbolic link"
        if not problem:
            path.open("rb").close()
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except OSError as exc:
        return None, f"cannot read {HOME_LOG}: {exc.strerror}"
    return (None, f"{HOME_LOG} {problem}") if problem else (path, None)


def _not_a_file(mode: int) -> Optional[str]:
    if stat.S_ISLNK(mode):
        return "is a symbolic link"
    return None if stat.S_ISREG(mode) else "is not a regular file"


def parse_exec_log(text: str) -> list[str]:
    """The command lines of the log that the rules judge (:func:`exec_lines`)."""
    return exec_lines(text).commands


def exec_lines(text: str) -> ExecLines:
    """The agent's commands in the log; a failed exec (``= -1``) is skipped. An argument strace cut at its ``-s``
    limit is left out of its command line: its text is a prefix, and a rule would judge the prefix.

    When the first exec that succeeded is the harness, its own execs (:func:`_harness_execs`) are left out whole, and
    its shell lines after them are ``unjudged``. Any other log is read as it is: nothing says which of its lines are
    the harness's.
    """
    commands: list[str] = []
    unjudged: list[str] = []
    execs = _successful(text)
    harness = _harness_execs(execs)
    cut = 0
    for e in execs:
        if e in harness:
            continue
        cut_texts = [a for a, was_cut in e.items if was_cut]
        cut += len(cut_texts)
        unjudged.extend(cut_texts)
        (unjudged if harness and _is_wrapper(e) else commands).extend(_command_lines(e))
    return ExecLines(commands, unjudged, cut)


def _successful(text: str) -> list[_Exec]:
    """The execs not known to have failed, in the order the log tells it."""
    out: list[_Exec] = []
    held: dict[str, tuple[int, re.Match[str]]] = {}  # an `<unfinished ...>` exec per pid, until its resumed line tells the result
    for number, line in enumerate((text or "").splitlines()):
        pid = _PID.match(line)
        key = (pid.group(1) or pid.group(2)) if pid else ""
        m = _EXECVE.search(line)
        ended = (number, m) if m else None
        # the marker starts a resumed line; an argument of another exec may hold the same text
        if line[pid.end() if pid else 0:].lstrip().startswith(_EXEC_RESUMED):
            ended = held.pop(key, None)
        elif m and line.rstrip().endswith("<unfinished ...>"):
            ended = held.get(key)
            held[key] = (number, m)
        if ended and not _EXEC_FAILED.search(line):
            out.append(_exec(key, *ended))
    # never resumed (the log ends first): nothing shows it failed
    return out + [_exec(key, *started) for key, started in held.items()]


def _exec(pid: str, start: int, m: re.Match[str]) -> _Exec:
    return _Exec(pid, start, strace_text(m.group("path")),
                 [(strace_text(a), bool(cut)) for a, cut in _ARGV_ITEM.findall(m.group("argv"))])


def _command_lines(e: _Exec) -> list[str]:
    if not e.items:
        return [e.path]
    # the executable is the path; argv[0] is whatever the process chose to call itself. A multi-call binary
    # (busybox) runs the tool that argv[0] names, so that command line is read as well.
    rest = [a for a, cut in e.items[1:] if not cut]
    name, cut = e.items[0]
    names = [e.path] if cut or posixpath.basename(e.path) == posixpath.basename(name) else [e.path, name]
    return [" ".join([n, *rest]) for n in names]


def _operand(e: _Exec) -> tuple[bool, str]:
    """Whether an interpreter's options say its first other argument is code (``-c``), and that argument (empty when
    there is none, or strace cut it). An option's separate value (``-X dev``) is taken for that argument."""
    code = False
    for arg, cut in e.items[1:]:
        if not arg.startswith("-"):
            return code, "" if cut else arg
        code = code or bool(_CODE_OPTION.fullmatch(arg))
    return code, ""


def _in_harness_dir(path: str) -> bool:
    return posixpath.normpath(path).startswith(HARNESS_DIR + "/")


def _is_harness(e: _Exec) -> bool:
    """The harness's executable, or an interpreter whose script is it."""
    if _in_harness_dir(e.path):
        return True
    code, script = _operand(e)
    return bool(_INTERPRETER.fullmatch(posixpath.basename(e.path))) and not code and _in_harness_dir(script)


def _harness_execs(execs: list[_Exec]) -> list[_Exec]:
    """The first exec, and the next ones of its process, up to one that is not the harness. A script starts so:
    ``#!/usr/bin/env node`` execs node on it, and a launcher execs the binary. Without pids, the first exec alone."""
    ordered = sorted(execs, key=lambda e: e.start)
    same_process = [e for e in ordered if e.pid and e.pid == ordered[0].pid]
    return list(takewhile(_is_harness, same_process or ordered[:1]))


def _is_wrapper(e: _Exec) -> bool:
    """The shell line Claude Code runs a Bash command in: it sources a shell snapshot, then evals the command."""
    code, script = _operand(e)
    snapshot = _SNAPSHOT.search(script) if code and _SHELL.fullmatch(posixpath.basename(e.path)) else None
    return bool(snapshot and _EVAL.search(script, snapshot.end()))
