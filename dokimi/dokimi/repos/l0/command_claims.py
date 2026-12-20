# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Path claims from the words of one shell command: the script ``python`` runs and the files it is given (#2076).

:meth:`.Scan.check_command` calls :func:`check` once per simple command, after any ``cd`` in the fence or span.
"""

from __future__ import annotations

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


def check(scan: Scan, file: str, line: int, toks: list[str], text: str) -> None:
    if toks[0] in ("python", "python3") and len(toks) > 1 and toks[1].endswith(".py"):
        claim(scan, file, line, "script_path", toks[1], text)
        for before, word in zip(toks[1:], toks[2:], strict=False):  # a word right after an option is its value
            if not before.startswith("-") and _is_input(word):
                claim(scan, file, line, "path", word, text, may_be_output=True)
