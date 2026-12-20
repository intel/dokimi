# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Path claims from the words of one shell command: the script ``python`` runs and the files it is given (#2076).

:meth:`.Scan.check_command` calls :func:`check` once per simple command, after any ``cd`` in the fence or span.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import braces

if TYPE_CHECKING:
    from .core import Scan


def claim(scan: Scan, file: str, line: int, kind: str, word: str, text: str, may_be_output: bool = False) -> None:
    """A ``kind`` claim for ``word``, resolved as the script is (the guidance file's directory and each one above it,
    or the directory of a ``cd``). ``may_be_output``: a file the tree lacks is ``unresolved``, not ``fail``, since the
    command may write it; ``--baseline`` still fails one that resolved there and is gone."""
    r = scan.resolve_path(file, word)
    if r:
        status = "unresolved" if may_be_output and r[0] == "fail" else r[0]
        scan.add(file, line, kind, word, status, r[1], text, match=scan.matched if status.startswith("ok") and "{" not in word else "")  # a brace is judged per alternative


def _is_input(word: str) -> bool:
    """A relative path an argument names: no expansion or placeholder (``$``: a substitution and ``<f>`` are ``$_`` by now; ``{dir}`` has no comma), no URL.
    ``resolve_path`` reads no word that starts with ``-`` (an option) or ``~``."""
    return (not word.startswith("/") and "$" not in word and not ("{" in word and "," not in word)
            and braces.pathlike(word))


_SPHINX_VALUE = frozenset({"-b", "-M", "-c", "-d", "-D", "-t", "-A", "-j", "-w"})  # the options of `sphinx-build` that take a value


def _sphinx_source(scan: Scan, file: str, line: int, toks: list[str], text: str) -> None:
    """``sphinx-build [options] SOURCEDIR OUTPUTDIR``: the first word that is no option or its value (``-M html``, ``-b html``)
    is the source directory, an input, so a miss is ``fail`` as for a code span; the output directory gives no claim."""
    words = iter(toks[1:])
    for word in words:
        if word in _SPHINX_VALUE:
            next(words, None)
        elif not word.startswith("-"):
            if _is_input(word):
                claim(scan, file, line, "path", word, text)
            return


_VENV_BIN = re.compile(r"(?:^|/)\.?(?:venv|env)/(?:bin|Scripts)/")  # `.venv/bin/python`: a virtualenv's executable, installed, never tracked


def _by_path(word: str) -> bool:
    """A first word that runs a script by its path (``ci/build.py``, ``./ci/check.sh``): it holds a ``/`` and is no directory,
    glob or virtualenv executable."""
    return ("/" in word and not word.endswith("/") and not any(c in word for c in "*?[{") and not _VENV_BIN.search(word)
            and _is_input(word))


def _shell_script(toks: list[str]) -> str:
    """The script ``bash`` or ``sh`` runs: the first word after its options (``-e``, ``-x``, ``-o pipefail``); none for ``-c``."""
    words = iter(toks[1:])
    for word in words:
        if word in ("-o", "+o"):
            next(words, None)
        elif re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word):
            return ""  # a command string
        elif not word.startswith(("-", "+")):
            return word
    return ""


def reads(toks: list[str]) -> bool:
    """Whether a code span with these words is a command :func:`check` reads, besides the ones of ``adapters.COMMANDS``:
    ``sphinx-build``, and a script run by its path with arguments (a span of one word is a ``path`` claim)."""
    return bool(toks) and (toks[0] == "sphinx-build" or len(toks) > 1 and _by_path(toks[0]))


def check(scan: Scan, file: str, line: int, toks: list[str], text: str) -> None:
    if toks[0] == "sphinx-build":
        _sphinx_source(scan, file, line, toks, text)
    elif toks[0] in ("bash", "sh"):
        if _is_input(script := _shell_script(toks)):
            claim(scan, file, line, "script_path", script, text)
    elif _by_path(toks[0]):
        claim(scan, file, line, "script_path", toks[0], text)
    elif toks[0] in ("python", "python3") and len(toks) > 1 and toks[1].endswith(".py"):
        claim(scan, file, line, "script_path", toks[1], text)
        for before, word in zip(toks[1:], toks[2:], strict=False):  # a word right after an option is its value
            if not before.startswith("-") and _is_input(word):
                claim(scan, file, line, "path", word, text, may_be_output=True)
