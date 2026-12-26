# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Path claims from the words of one shell command: the script ``python`` runs and the files it is given (#2076).

:meth:`.Scan.check_command` calls :func:`check` once per simple command, after any ``cd`` in the fence or span.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from . import braces, declined

if TYPE_CHECKING:  # mutation-ok[negate-condition]: the import is read by type checkers only, `from __future__ import annotations` keeps the names unevaluated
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


def pytest_word(word: str) -> tuple[str, str, bool]:
    """The path, the node and whether the path is a template of a pytest argument. A ``<placeholder>`` before ``::`` is read as ``*``,
    so the path is a glob; one in the node is no glob and is skipped, as is a ``$VAR`` or a literal ``$_``."""
    path, _, node = word.partition("::")
    glob = getattr(word, "glob", path).partition("::")[0]
    return glob, node, glob != path


def claim(scan: Scan, file: str, line: int, kind: str, word: str, text: str, may_be_output: bool = False, bare_input: bool = False, runs: bool = False,
          package: bool = False, must: str = "", listed: bool = False) -> None:
    """A ``kind`` claim for ``word``, resolved as the script is (the guidance file's directory and each one above it,
    or the directory of a ``cd``). ``may_be_output``: a file the tree lacks is ``unresolved``, not ``fail``, since the
    command may write it; ``--baseline`` still fails one that resolved there and is gone. A path that leaves the tree
    (``pip install -e ../dpctl``, a sibling checkout) is ``unresolved`` too: the tree cannot show whether it exists.
    ``bare_input``: a bare name the command reads (the source of ``sphinx-build``, a file of an install command) and no file has is ``fail``, unless
    a ``.gitignore`` rule, a build rule or a declared dependency explains it, as the position makes it an input; a wildcard or a brace stays ``unresolved``. ``runs``: the word is a file a command runs, so a directory
    of that name is ``fail``, even where ``may_be_output`` makes a missing file ``unresolved``, unless ``package``: ``python DIR`` runs
    the ``__main__.py`` of a directory, which is then the match. ``must``: ``file`` or ``directory``, what the command needs the word to be,
    else ``fail``; a wildcard is judged by its first match. ``listed``: the word is the first of a line in a fence with no language, which may
    list files and folders (``src/api   HTTP handlers``) as well as run one, so a miss or a directory is ``unresolved``. A brace is judged for each alternative of a script a command runs and of a word with ``must``, as the combined verdict keeps only the last match."""
    r = scan.resolve_path(file, word)
    if r is None:
        declined.action(scan, file, line, kind, word, text)
    if r:
        matched, directory = scan.matched, False
        if (runs or must) and r[0] != "fail":  # mutation-ok[drop-clause]: with neither `runs` nor `must` the loop's two conditions are false, so it only re-resolves the alternatives; an unresolved brace (`{a,b*}`) is checked too
            for alt in braces.expand(word) or [word]:
                if alt != word:
                    scan.resolve_path(file, alt, alt=True)
                found = scan.matched or scan.glob_hit  # a wildcard is judged by the first path it matches, as the shell passes it first
                if found and runs and not scan.is_file(found):
                    main = posixpath.join(found, "__main__.py")
                    if package and scan.is_file(main):
                        matched = main if scan.matched else ""  # a wildcard is no single-match claim, so its entry point is not recorded
                    else:
                        r, directory = ("fail", f"{found} is a directory, not a file the command runs"), True
                        break
                elif found and must and scan.is_file(found) != (must == "file"):
                    r, directory = ("fail", f"{found} is a {'directory' if must == 'file' else 'file'}, not a {must}"), True
                    break
        if bare_input and r[0] == "unresolved" and r[1].startswith("tried ") and not scan.explanation(*r):
            r = "fail", r[1]
        status = "unresolved" if r[0] == "fail" and (listed or not directory and (may_be_output or r[1].endswith("outside the repository"))) else r[0]
        scan.add(file, line, kind, word, status, r[1], text, match=matched if status.startswith("ok") and "{" not in word else "")  # a brace is judged per alternative


def _is_input(word: str) -> bool:
    """A relative path an argument names: no expansion or placeholder (``$``: a substitution and ``<f>`` are ``$_`` by now; ``{dir}`` has no comma), no URL.
    ``resolve_path`` reads no word that starts with ``-`` (an option) or ``~``."""
    return (not word.startswith("/") and "$" not in word and not ("{" in word and "," not in word)
            and braces.pathlike(word))


_SPHINX_VALUE = frozenset({"-b", "-M", "-c", "-d", "-D", "-t", "-A", "-j", "-w", "--builder", "--conf-dir", "--doctree-dir", "--define",
                           "--html-define", "--tag", "--jobs", "--warning-file"})  # the options of `sphinx-build` that take a value
_NAME = re.compile(r"\w[\w.-]*/?")  # a directory written as a bare name (`docs`)


def _sphinx_source(scan: Scan, file: str, line: int, toks: list[str], text: str) -> None:
    """``sphinx-build [options] SOURCEDIR OUTPUTDIR``: the first word that is no option or its value (``-M html``, ``--builder html``)
    is the source directory, an input, so a miss is ``fail`` as for a code span; a bare name such as ``docs`` is one too, as the
    position makes it a directory. The output directory gives no claim."""
    words = iter(toks[1:])
    for word in words:
        if word in _SPHINX_VALUE:
            next(words, None)
        elif not word.startswith("-"):
            if _is_input(word) or _NAME.fullmatch(word):
                claim(scan, file, line, "path", word, text, bare_input="/" not in posixpath.normpath(word), must="directory")  # `docs/` and `./docs` are the bare name `docs`
            return


_VENV_BIN = re.compile(r"(?:^|/)\.?(?:venv|env)/(?:bin|Scripts)/")  # `.venv/bin/python`: a virtualenv's executable, installed, never tracked


def _by_path(word: str) -> bool:
    """A first word that runs a script by its path (``ci/build.py``, ``./ci/check.sh``): it holds a ``/`` and is no directory,
    glob or virtualenv executable."""
    return ("/" in word and not word.endswith("/") and not any(c in word for c in "*?[{") and not _VENV_BIN.search(word)
            and _is_input(word))


def _shell_script(toks: list[str]) -> str:
    """The script ``bash`` or ``sh`` runs: the first word after its options (``-e``, ``-x``, ``-o pipefail``, ``-O extglob``, ``--rcfile FILE``); none for ``-c`` or
    ``-s`` (a command string, the program from stdin: the words after them are its arguments) or for ``-`` (stdin)."""
    words = iter(toks[1:])
    for word in words:
        if word in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            next(words, None)
        elif word == "-" or re.fullmatch(r"-[A-Za-z]*[cs][A-Za-z]*", word):
            return ""
        elif re.fullmatch(r"[-+][A-Za-z]*[oO]", word):
            next(words, None)  # `-euo pipefail`: the last of combined flags takes the value
        elif not word.startswith(("-", "+")):
            return word
    return ""


_PIP = ("-r", "--requirement", "-c", "--constraint", "-e", "--editable")
_EDITABLE = ("-e", "--editable")
_SYNC_VALUE = frozenset({"-p", "--python", "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "--index", "--default-index",
                         "--trusted-host", "--python-executable", "--python-version", "--python-platform", "--pip-args", "--target", "--prefix",
                         "--cache-dir", "--config-file", "--config", "--directory", "--project", "--link-mode", "--index-strategy",
                         "--keyring-provider", "--no-binary", "--only-binary", "--reinstall-package", "--color", "--exclude-newer",
                         "--allow-insecure-host", "-C", "--config-setting", "--config-settings", "--config-settings-package", "--refresh-package",
                         "--no-build-package", "--no-binary-package", "--no-build-isolation-package", "--no-editable-package", "--no-sources-package",
                         "--exclude-newer-package", "--torch-backend"})  # the options of `uv pip sync` and `pip-sync` that take a value
# the words that start an install command -> the options whose value is a file, and whether its other words are files too
# (`uv pip sync` and `pip-sync` read the requirements files they are given)
_INSTALLS: dict[tuple[str, ...], tuple[tuple[str, ...], bool]] = {
    **{(*head, "install"): (_PIP, False) for head in (("pip",), ("pip3",), ("python", "-m", "pip"), ("python3", "-m", "pip"), ("uv", "pip"))},
    ("uv", "pip", "sync"): (_PIP, True), ("pip-sync",): (_PIP, True),
    **{(tool, *sub): (opts, False) for tool in ("conda", "mamba", "micromamba")
       for sub, opts in ((("env", "create"), ("-f", "--file")), (("env", "update"), ("-f", "--file")), (("install",), ("--file",)), (("create",), ("--file",)))},
    **{(tool, sub): (("-f", "--file"), False) for tool in ("mamba", "micromamba") for sub in ("install", "create")},  # `-f` is `--file` there; for `conda` it is `--force`
}


def _install(toks: list[str]) -> tuple[list[str], tuple[str, ...], bool] | None:
    """The words after an install command, the options whose value is a file and whether its other words are; ``None`` for another command.
    ``python`` may take options and spell the module ``-mpip`` (``python -u -m pip install``), as :func:`_module_args` reads them."""
    if toks[0] in ("python", "python3"):
        name, rest = _module_args(toks)
        if name == "pip" and rest[:1] == ["install"]:
            return rest[1:], _PIP, False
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
    """A ``path`` claim for each file or package directory an install command (:func:`_install`) reads: an input, so a bare name no file has is
    ``fail`` (``bare_input`` of :func:`claim`), written ``requirements``, ``reqs.txt``, ``./reqs.txt`` or ``pkg/``."""
    words, names, positional = found
    files = [(opt, re.sub(r"\[[^\]]*\]$", "", value) if opt in _EDITABLE else value) for opt, value in _values(words, names)]  # `-e ./pkg[dev]` is `./pkg`; `-r a[dev]` is the file of that name
    if positional:
        rest = iter(words)
        for word in rest:
            if word in names or word in _SYNC_VALUE:
                next(rest, None)  # the value of an option
            elif not word.startswith("-"):
                files.append(("", word))
    for opt, word in files:
        if _is_input(word) or _NAME.fullmatch(word):  # a bare name (`-e pkg`, `-r requirements`) is a file here, as the position makes it one; `.` has no shape of a path claim
            claim(scan, file, line, "path", word, text, bare_input="/" not in posixpath.normpath(word), must="" if opt in _EDITABLE else "file")  # `-e` takes a package directory, the others a file the installer reads


_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_INTERPRETER_VALUE = "cmWXQ"  # the short options of `python` that take a value, `-c` and `-m` among them


def _option(word: str) -> tuple[str, str]:
    """The first short option of ``word`` that takes a value and the rest of the word after it (``-ucpass``: ``c``, ``pass``; ``-um``: ``m``, empty);
    ``--check-hash-based-pycs``, the one long option that takes its value as the next word, is ``-``, empty (the value is skipped like ``-X``'s);
    empty for another long option, a word that is no option and a cluster of flags."""
    if word == "--check-hash-based-pycs":
        return "-", ""
    if not word.startswith("-") or word.startswith("--"):
        return "", ""
    for i, char in enumerate(word[1:], 2):
        if char in _INTERPRETER_VALUE:
            return char, word[i:]
    return "", ""


def _module_args(toks: list[str]) -> tuple[str, list[str]]:
    """The module of ``python [options] -m MODULE`` and the words after it; none when the command runs a script, ``-c`` or ``pytest`` (the pytest adapter reads that)."""
    words = iter(toks[1:])
    for word in words:
        option, value = _option(word)
        if option == "m":  # `-m tools.gen`, `-mtools.gen` or `-um tools.gen`
            name = value or next(words, "")
            return (name, list(words)) if _MODULE.fullmatch(name) and name != "pytest" else ("", [])
        if word == "-" or option == "c":
            return "", []  # mutation-ok[return-none]: the caller reads a falsy name as no module; after `-c CODE`, `-cCODE` and stdin a later `-m` is an argument
        if option:
            if not value:
                next(words, None)  # the value of `-X`, `-W` or `-Q` is the next word
        elif not word.startswith("-"):
            return "", []  # mutation-ok[return-none]: the caller reads a falsy name as no module
    return "", []  # mutation-ok[return-none]: the same


def _module_of(toks: list[str]) -> str:
    """The module ``python [options] -m MODULE`` runs (see :func:`_module_args`)."""
    return _module_args(toks)[0]


def _script_index(toks: list[str]) -> int:
    """The place of the ``.py`` script of ``python [options] X.py``, after flags such as ``-u`` and ``-B`` and the values of ``-X``; 0 for none
    (``-c`` and ``-m`` end the options, and a word that is no ``.py`` file is not a script this reads)."""
    words = enumerate(toks[1:], 1)
    for i, word in words:
        option, value = _option(word)
        if option in ("c", "m") or word == "-":
            return 0  # stdin ends the options as `-c` and `-m` do, also inside a cluster (`-ucpass`)
        if option:
            if not value:
                next(words, None)
        elif not word.startswith("-"):
            return i if word.endswith(".py") else 0
    return 0  # mutation-ok[bump-int]: with only options left, `toks[1]` is an option or its value, which `resolve_path` reads as no claim, and no later word is an input


def _run_module(scan: Scan, file: str, line: int, name: str, text: str, bases: list[str]) -> None:
    """``python -m a.b``: ``a/b.py``, or ``a/b/__main__.py`` of a package, at the import root that holds ``a``: the root or ``src/``
    of the directory of a ``cd``, else of the tree or of a directory from ``file`` up, nearest first (the root only for a file the harness
    reads from the root, as ``core.ancestors`` has it). As Python picks, a package
    (``__init__.py``) comes before a module of its name at each level, and only a package's ``__main__.py`` is run. A top-level
    directory with no ``__init__.py`` is a namespace package, read only when no root holds a regular package or module of its name.
    Only a package or module of the tree is read, so ``pip``, ``venv`` and ``http.server`` give no claim, only a note a baseline reads (:func:`.declined.module`); a missing module or ``__main__.py`` is ``fail``,
    but ``unresolved`` in such a directory (``python -m alembic`` beside ``alembic/env.py``), since an installed package of the name is run before it."""
    if (cd := scan.cd_dirs) is not None:
        bases = cd  # `python -m` imports from the directory it runs in
    roots = [r for b in bases for r in (b, posixpath.join(b, "src"))]
    parts = name.split(".")
    top = parts[0]
    home = next((r for r in roots if scan.is_file(posixpath.join(r, top, "__init__.py")) or scan.is_file(posixpath.join(r, top + ".py"))), None)
    namespace = home is None
    if namespace:  # a namespace package (a directory with no `__init__.py`) comes after a regular package or module at any root
        home = next((r for r in roots if scan.exists(posixpath.join(r, top)) and not scan.is_file(posixpath.join(r, top))), None)
    if home is None:
        declined.module(scan, file, line, name, text, roots)
        return
    miss = "unresolved" if namespace else "fail"  # an installed package of the name comes before that directory, so what it lacks may be there
    def package(pkg: str) -> bool:
        return scan.is_file(posixpath.join(pkg, "__init__.py")) or not scan.is_file(pkg + ".py") and scan.exists(pkg) and not scan.is_file(pkg)  # a regular package, or a namespace one

    here = home
    for part in parts[:-1]:
        here = posixpath.join(here, part)
        if not package(here):
            scan.add(file, line, "script_path", name, miss, f"no module {name} in the package {top}", text)
            return
    pkg = posixpath.join(here, parts[-1])
    if package(pkg):
        main = posixpath.normpath(posixpath.join(pkg, "__main__.py"))
        if scan.is_file(main):
            scan.add(file, line, "script_path", name, "ok", main, text, match=main)
        else:
            scan.add(file, line, "script_path", name, miss, f"package {name} has no __main__.py", text)
    elif scan.is_file(pkg + ".py"):
        found = posixpath.normpath(pkg + ".py")
        scan.add(file, line, "script_path", name, "ok", found, text, match=found)
    else:
        scan.add(file, line, "script_path", name, miss, f"no module {name} in the package {top}", text)


def prompted(lines: list[tuple[int, str]], prompt: re.Pattern[str], start: re.Pattern[str]) -> list[tuple[int, str]]:
    """The lines of a shell fence that are commands: from the first line with a ``$ `` prompt (``start``) on, only the ones with a
    ``prompt``, the others are pasted output (``tests/test_old.py .... [100%]``); the lines before it, and every line of a fence
    with no ``$`` prompt, are commands (a line that starts with ``> `` is output of ``npm run build`` there)."""
    first = next((i for i, (_, raw) in enumerate(lines) if start.match(raw)), len(lines))
    return lines[:first] + [(n, raw) for n, raw in lines[first:] if prompt.match(raw)]


def reads(toks: list[str]) -> bool:
    """Whether a code span with these words is a command :func:`check` reads, besides the ones of ``adapters.COMMANDS``:
    ``sphinx-build``, an install command, a script ``bash`` or ``sh`` runs, and a script run by its path with arguments (a span of
    one word is a ``path`` claim)."""
    return bool(toks) and (toks[0] == "sphinx-build" or _install(toks) is not None or len(toks) > 1 and _by_path(toks[0]) and not _renames(toks)
                           or toks[0] in ("bash", "sh") and _is_input(_shell_script(toks)))


_ARROW = re.compile(r"(?:^| )(?:-{1,2}|=) >(?: |$)|[→⇒]")  # `->`, `-->` and `=>` are three words after ``shell_items``, as `>` is an operator there


def _renames(toks: list[str]) -> bool:
    """Whether the words hold an arrow (``src/old.py -> src/new.py``): a rename or a mapping the guidance describes, no command."""
    return bool(_ARROW.search(" ".join(toks)))


def _run_by_path(scan: Scan, file: str, line: int, toks: list[str], text: str, listed: bool) -> None:
    """A script run by its path: ``./build/app`` is built, ``ci/build.py`` is tracked. In a fence with no language, a first word with no ``./`` may be
    a listed file or folder, and an arrow makes the words a rename, no command."""
    if not _renames(toks):
        claim(scan, file, line, "script_path", toks[0], text, may_be_output=not posixpath.splitext(toks[0])[1], runs=True,
              listed=listed and not toks[0].startswith("./"))


def check(scan: Scan, file: str, line: int, toks: list[str], text: str, bases: list[str], listed: bool = False) -> None:
    if (install := _install(toks)) is not None:
        _check_install(scan, file, line, install, text)
    elif toks[0] == "sphinx-build":
        _sphinx_source(scan, file, line, toks, text)
    elif toks[0] in ("bash", "sh"):
        if _is_input(script := _shell_script(toks)):
            claim(scan, file, line, "script_path", script, text, runs=True)
    elif _by_path(toks[0]):
        _run_by_path(scan, file, line, toks, text, listed)
    elif toks[0] in ("python", "python3") and (name := _module_of(toks)):
        _run_module(scan, file, line, name, text, bases)
    elif toks[0] in ("python", "python3") and (at := _script_index(toks)):
        claim(scan, file, line, "script_path", toks[at], text, runs=True, package=True)
        for before, word in zip(toks[at:], toks[at + 1:], strict=False):  # a word right after an option is its value
            if not before.startswith("-") and _is_input(word):
                claim(scan, file, line, "path", word, text, may_be_output=True)
