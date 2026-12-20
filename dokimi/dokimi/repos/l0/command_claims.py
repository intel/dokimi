# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Path claims from the words of one shell command: the script ``python`` runs and the files it is given (#2076).

:meth:`.Scan.check_command` calls :func:`check` once per simple command, after any ``cd`` in the fence or span.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from . import braces

if TYPE_CHECKING:
    from .core import Scan


PLACEHOLDER = "$\ue000"  # what ``shell_items`` writes for a ``<placeholder>``, until :func:`marked` reads the word


class Placeholder(str):
    """A shell word with a ``<placeholder>`` in it. It is ``$_`` there, like an expansion, so a reader that skips an
    expansion skips it; ``glob`` is the word with each placeholder as ``*``. A literal ``$_`` is a plain ``str``."""

    glob: str


def marked(word: str) -> str:
    """``word`` as :class:`Placeholder` when ``shell_items`` wrote a placeholder in it, else itself."""
    if "\ue000" not in word:
        return word
    holes = Placeholder(word.replace("\ue000", "_"))
    holes.glob = word.replace(PLACEHOLDER, "*")
    return holes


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


_PIP = ("-r", "--requirement", "-c", "--constraint", "-e", "--editable")
# the words that start an install command -> the options whose value is a file, and whether its other words are files too
# (`uv pip sync` and `pip-sync` read the requirements files they are given)
_INSTALLS: dict[tuple[str, ...], tuple[tuple[str, ...], bool]] = {
    **{(*head, "install"): (_PIP, False) for head in (("pip",), ("pip3",), ("python", "-m", "pip"), ("python3", "-m", "pip"), ("uv", "pip"))},
    ("uv", "pip", "sync"): (_PIP, True), ("pip-sync",): (_PIP, True),
    **{(tool, *sub): (opts, False) for tool in ("conda", "mamba", "micromamba")
       for sub, opts in ((("env", "create"), ("-f", "--file")), (("env", "update"), ("-f", "--file")), (("install",), ("--file",)), (("create",), ("--file",)))},
}


def _install(toks: list[str]) -> tuple[list[str], tuple[str, ...], bool] | None:
    """The words after an install command, the options whose value is a file and whether its other words are; ``None`` for another command."""
    for head, (names, positional) in _INSTALLS.items():
        if tuple(toks[:len(head)]) == head:
            return toks[len(head):], names, positional
    return None


def _values(words: list[str], names: tuple[str, ...]) -> list[tuple[str, str]]:
    """Each (option, value) of ``names`` in ``words``: ``-r FILE``, ``-rFILE``, ``--requirement FILE`` and ``--requirement=FILE``."""
    found = []
    for i, word in enumerate(words):
        opt, equals, value = word.partition("=")
        if word in names:
            found += [(word, words[i + 1])] if i + 1 < len(words) else []
        elif equals and opt in names and opt.startswith("--"):
            found.append((opt, value))
        elif len(word) > 2 and not word.startswith("--") and word[:2] in names:
            found.append((word[:2], word[2:]))
    return found


def _check_install(scan: Scan, file: str, line: int, found: tuple[list[str], tuple[str, ...], bool], text: str) -> None:
    words, names, positional = found
    files = [re.sub(r"\[[^\]]*\]$", "", value) for _, value in _values(words, names)]  # `-e ./pkg[dev]` is `./pkg`
    if positional:
        files += [word for before, word in zip(["", *words], words, strict=False) if not before.startswith("-") and not word.startswith("-")]
    for word in files:
        if _is_input(word):  # `.` has no shape of a path claim
            claim(scan, file, line, "path", word, text)


_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_INTERPRETER_VALUE = frozenset({"-X", "-W", "-Q"})  # the options of `python` that take a value


def _module_of(toks: list[str]) -> str:
    """The module of ``python [options] -m MODULE``; none when the command runs a script, ``-c`` or ``pytest`` (the pytest adapter reads that)."""
    words = iter(toks[1:])
    for word in words:
        if word == "-m":
            name = next(words, "")
            return name if _MODULE.fullmatch(name) and name != "pytest" else ""
        if word in _INTERPRETER_VALUE:
            next(words, None)
        elif not word.startswith("-"):
            return ""
    return ""


def _run_module(scan: Scan, file: str, line: int, name: str, text: str) -> None:
    """``python -m a.b``: ``a/b.py``, or ``a/b/__main__.py`` of a package, at an import root (the root or ``src/`` of the tree
    or of a directory from ``file`` up). Only a package the tree holds there is read, so ``pip``, ``venv`` and ``http.server`` give
    no claim; a module or ``__main__.py`` missing from one is ``fail``."""
    bases, d = [""], posixpath.dirname(file)
    while d:  # the directory of the file, each one above it, then the root: nearest first
        bases.insert(len(bases) - 1, d)
        d = posixpath.dirname(d)
    roots = [r for b in bases for r in (b, posixpath.join(b, "src"))]
    rel, top = name.replace(".", "/"), name.partition(".")[0]
    if not any(scan.exists(posixpath.join(r, top, "__init__.py")) or scan.exists(posixpath.join(r, top + ".py")) for r in roots):
        return
    for leaf in (rel + ".py", rel + "/__main__.py"):
        if found := next((p for r in roots if scan.exists(p := posixpath.normpath(posixpath.join(r, leaf)))), ""):
            scan.add(file, line, "script_path", name, "ok", found, text, match=found)
            return
    package = any(scan.exists(posixpath.join(r, rel, "__init__.py")) for r in roots)
    scan.add(file, line, "script_path", name, "fail", f"package {name} has no __main__.py" if package else f"no module {name} in the package {top}", text)


def reads(toks: list[str]) -> bool:
    """Whether a code span with these words is a command :func:`check` reads, besides the ones of ``adapters.COMMANDS``:
    ``sphinx-build``, an install command, and a script run by its path with arguments (a span of one word is a ``path`` claim)."""
    return bool(toks) and (toks[0] == "sphinx-build" or _install(toks) is not None or len(toks) > 1 and _by_path(toks[0]))


def check(scan: Scan, file: str, line: int, toks: list[str], text: str) -> None:
    if (install := _install(toks)) is not None:
        _check_install(scan, file, line, install, text)
    elif toks[0] == "sphinx-build":
        _sphinx_source(scan, file, line, toks, text)
    elif toks[0] in ("bash", "sh"):
        if _is_input(script := _shell_script(toks)):
            claim(scan, file, line, "script_path", script, text)
    elif _by_path(toks[0]):
        claim(scan, file, line, "script_path", toks[0], text)
    elif toks[0] in ("python", "python3") and (name := _module_of(toks)):
        _run_module(scan, file, line, name, text)
    elif toks[0] in ("python", "python3") and len(toks) > 1 and toks[1].endswith(".py"):
        claim(scan, file, line, "script_path", toks[1], text)
        for before, word in zip(toks[1:], toks[2:], strict=False):  # a word right after an option is its value
            if not before.startswith("-") and _is_input(word):
                claim(scan, file, line, "path", word, text, may_be_output=True)
