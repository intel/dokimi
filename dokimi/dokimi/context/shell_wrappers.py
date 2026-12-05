# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Find the command after leading shell wrappers."""

from __future__ import annotations

import re
from pathlib import Path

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
