# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Built-in test runners explicitly named by GitHub Actions or by standalone test modules."""

from __future__ import annotations

import ast
import fnmatch
import posixpath
import re
import shlex
from collections.abc import Callable, Iterator
from typing import Any

import yaml

from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.pytest_files import DEFAULT_TEST_FILES
from dokimi.repos.l0.workflows import runnable

from .files import is_generated, is_test_file

_WORD = re.compile(r"[\w./:@=,+-]+")
# PyYAML raises these, not YAMLError, for a value that does not fit its tag (``2026-02-30``, ``!!int ""``) or nesting
# too deep, as in frontmatter.py: the workflow cannot be read, so it is skipped.
_YAML_ERRORS = (yaml.YAMLError, AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError)


def _unittest_script(text: str) -> bool:
    if "unittest" not in text:
        return False
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError):
        return False
    modules = {a.asname or a.name for stmt in body if isinstance(stmt, ast.Import)
               for a in stmt.names if a.name == "unittest"}
    for stmt in body:
        match stmt:
            case ast.If(test=ast.Compare(left=ast.Name(id="__name__"), ops=[ast.Eq()],
                                        comparators=[ast.Constant(value="__main__")]), body=guarded):
                for expr in guarded:
                    match expr:
                        case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=module), attr="main"))):
                            if module in modules:
                                return True
    return False


_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")


def _pytest_command(words: list[str]) -> bool:
    """``pytest`` or ``python -m pytest`` as the command's own words (``pytest-cov`` and ``pip install pytest`` are not)."""
    if words and _PYTHON.fullmatch(words[0]):
        words = words[2:] if words[1:2] == ["-m"] else []
    return words[:1] == ["pytest"]


def _python_test(scan: Scan, words: list[str], uv_run: bool, directory: str) -> bool:
    if words and _PYTHON.fullmatch(words[0]):
        if words[1:3] == ["-m", "unittest"]:
            return True
        words = words[1:]
    elif not uv_run:
        return False
    if not words or not words[0].endswith(".py"):
        return False
    script = posixpath.normpath(posixpath.join(directory, words[0]))
    # mutation-ok[drop-clause]: ``scan.text`` of a path outside the scan is empty, which is no unittest script
    return script in scan.file_set and not is_generated(script) and _unittest_script(scan.text(script))


# The ``uv run`` options that take the next word as their value (``--with x``). An option that moves the
# directory the command runs in (``--directory``, ``--project``) leaves the script unknown.
_UV_VALUE_OPTIONS = frozenset({"--with", "--with-editable", "--with-requirements", "--python", "-p", "--group",
                               "--extra", "--package", "--env-file", "--index", "--default-index", "--index-url",
                               "--extra-index-url", "--find-links", "-f", "--only-group", "--no-group"})
_UV_MOVING_OPTIONS = frozenset({"--directory", "--project"})
# Options that make uv run something other than the command that follows: a module (``-m``, read as ``python -m``),
# or a script it reads in its own way; the latter leave the command unknown.
_UV_MODULE_OPTIONS = frozenset({"-m", "--module"})
_UV_OTHER_RUNS = frozenset({"-s", "--script", "--gui-script"})


def _after_uv_options(words: list[str]) -> list[str] | None:
    """The command after the options of ``uv run`` (``uv run --frozen --with x python -m unittest``), or None when an
    option moves the working directory."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        option = words[i].split("=", 1)[0]
        if option == "--":  # the end of uv's options: the command follows
            return words[i + 1 :]
        if option in _UV_MOVING_OPTIONS or option in _UV_OTHER_RUNS:
            return None
        if option in _UV_MODULE_OPTIONS:
            return ["python", "-m", *words[i + 1 :]]
        i += 2 if option in _UV_VALUE_OPTIONS and "=" not in words[i] else 1
    return words[i:]


# Words that make a command print or list instead of run tests (pytest's ``-V`` is ``--version``, ``--co`` collects,
# ``--fixtures`` lists fixtures, ``--setup-plan`` and ``--setup-only`` set up or plan without executing a test)
_NO_TEST_FLAGS = frozenset({"--help", "--version", "--co", "--collect-only", "--collectonly",
                            "--fixtures", "--funcargs", "--fixtures-per-test", "--setup-plan", "--setup-only"})


# A cluster of short flags that reaches ``h`` or ``V`` before an option that takes a value (``k m p c o W r n``): the
# rest of the word after such an option is its value, so ``-qV`` prints the version and ``-kV`` selects ``V``
_SHORT_CLUSTER_NO_TEST = re.compile(r"-[A-UX-Zabdefgijlqstuvwxyz]*[hV][A-Za-z]*")


def _no_test_flag(word: str) -> bool:
    return word in _NO_TEST_FLAGS or _SHORT_CLUSTER_NO_TEST.fullmatch(word) is not None


def _runner(scan: Scan, command: str, directory: str) -> tuple[str, str] | None:
    if "\n" in command.strip():
        return None
    try:
        words = shlex.split(command)  # quotes are read as the shell reads them: ``node --test "tests/a.test.js"``
    except ValueError:
        return None
    if not words or not all(_WORD.fullmatch(word) for word in words):
        return None
    if any(_no_test_flag(arg) for arg in words):
        return None
    uv_run = words[:2] == ["uv", "run"]
    if uv_run:
        command_words = _after_uv_options(words[2:])
        if command_words is None:
            return None
        words = command_words
    if words[:2] == ["node", "--test"]:
        return "node", "node --test"
    if _pytest_command(words):
        return "python", "pytest"
    return ("python", "unittest") if _python_test(scan, words, uv_run, directory) else None


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _defaults(owner: dict) -> dict:
    return _mapping(_mapping(owner.get("defaults")).get("run"))


def _steps(workflow: dict) -> Iterator[tuple[str, str]]:
    for raw_job in _mapping(workflow.get("jobs")).values():
        job = _mapping(raw_job)
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        defaults = _defaults(workflow) | _defaults(job)
        for raw_step in steps:
            step = defaults | _mapping(raw_step)
            directory = step.get("working-directory", ".")
            if isinstance(step.get("run"), str) and _plain_directory(directory) and step.get("shell", "bash") in (
                "bash", "sh", "pwsh", "powershell", "cmd"
            ):
                yield step["run"], posixpath.normpath(directory)


def _plain_directory(directory: object) -> bool:
    """A working directory written as a plain relative path, with no ``..`` that would hide an unknown part
    (``missing/..``, ``${{ matrix.dir }}/..``)."""
    return isinstance(directory, str) and re.fullmatch(r"[\w./-]+", directory) is not None \
        and ".." not in directory.split("/")


def _workflow_runners(scan: Scan) -> Iterator[tuple[str, str, str, str]]:
    """Yield ecosystem, workflow, runner and working directory. The commands are never executed."""
    paths = runnable(scan)
    scan.preload(paths)  # mutation-ok[delete-statement]: one fetch for all; ``scan.text`` reads the same without it
    for path in paths:
        try:
            workflow = yaml.safe_load(scan.text(path))
        except _YAML_ERRORS:
            continue
        for command, directory in _steps(_mapping(workflow)):
            if directory not in scan.dir_set or not re.fullmatch(r"[\w./-]+", directory):
                continue
            if runner := _runner(scan, command, directory):
                yield runner[0], path, runner[1], directory


_NODE_IMPORT_BINDING = r"(?:[\w$]+|(?:[\w$]+\s*,\s*)?(?:\{[\w\s,$]{1,4096}\}|\*\s+as\s+[\w$]+))"
_NODE_TEST_IMPORT = re.compile(
    rf"""(?<![.\w$])(?:import\s*(?:{_NODE_IMPORT_BINDING}\s+from\s*)?['"]node:test['"]|require\s*\(\s*['"]node:test['"]\s*\))"""
)


def _node_test_script(text: str) -> bool:
    if "node:test" not in text:
        return False
    from pygments.lexers.javascript import JavascriptLexer
    from pygments.token import Comment, Keyword, Name, Text

    # Only a real import/require token qualifies. A quoted example, template string or comment cannot declare a runner,
    # and neither can a property call (``client . require(...)``): the token before it, past spaces and comments, is a dot.
    previous = ""
    for offset, token, value in JavascriptLexer().get_tokens_unprocessed(text):
        if token in Comment or token in Text:
            continue
        # mutation-ok[drop-clause]: a string or comment token holding just the bare word is never followed by the import
        if value in ("import", "require") and (token in Keyword or token in Name) and previous not in (".", "?.") \
                and _NODE_TEST_IMPORT.match(text, offset) is not None:
            return True
        previous = value
    return False


def _first_test(scan: Scan, paths: list[str], uses_runner: Callable[[str], bool]) -> str | None:
    """Fetch candidates in small batches on a blob-less clone and stop once the runner is verified."""
    for start in range(0, len(paths), 32):  # mutation-ok[bump-int]: the batch size only sets how many are fetched at once
        batch = paths[start:start + 32]  # mutation-ok[bump-int]: as above
        scan.preload(batch)  # mutation-ok[delete-statement]: ``scan.text`` reads the same without it
        for path in batch:
            if uses_runner(scan.text(path)):
                return path
    return None


# The file names ``node --test`` runs by default that :func:`is_test_file` does not name (``test.mjs``, ``test-a.js``).
_NODE_DEFAULT_TEST = re.compile(r"(?:^|/)(?:test|test-[^/]*|[^/]*[-_]test)\.[cm]?js$")


def test_runners(scan: Scan, roots: list[str], covered: frozenset[str]) -> Iterator[tuple[str, str, str, str]]:
    """The test runners of the project roots not in ``covered`` (the roots that already have a test check): a
    workflow step's runner, then, for a root still without one, a standalone test module, then a file pytest collects
    by default (``test_*.py``, ``*_test.py``). Each root is decided on its
    own, so a check in one root does not hide the runner of another."""

    def root_of(path: str) -> str:
        return max((r for r in roots if path == r or path.startswith(r + "/")), key=len, default=".")

    # a step's working directory may sit below its project root (``pkg/tests``): the check is the root's (§8.1)
    workflows = [(e, path, r, root_of(d)) for e, path, r, d in _workflow_runners(scan) if root_of(d) not in covered]
    yield from dict.fromkeys(workflows)
    covered = covered | {w[3] for w in workflows}
    candidates = [f for f in scan.files if (is_test_file(f) or _NODE_DEFAULT_TEST.search(f) or _pytest_collects(f))
                  and not is_generated(f)]
    groups: dict[str, list[str]] = {}  # the candidates under each deepest project root, so each root has its own check
    for f in candidates:
        if (root := root_of(f)) not in covered:
            groups.setdefault(root, []).append(f)
    for ecosystem, runner, suffixes, predicate in (
        ("python", "unittest", (".py",), _unittest_script), ("node", "node:test", (".js", ".mjs", ".cjs"), _node_test_script)
    ):
        for directory in sorted(groups):
            evidence = _first_test(scan, [f for f in groups[directory] if f.endswith(suffixes)], predicate)
            if evidence:
                covered = covered | {directory}
                yield ecosystem, evidence, runner, directory
    for directory in sorted(groups.keys() - covered):
        if evidence := _default_pytest_file(scan, groups[directory]):
            yield "python", evidence, "pytest", directory


def _default_pytest_file(scan: Scan, files: list[str]) -> str | None:
    """The first file, in path order, that pytest collects by default (the rule of ``repo scan``'s pytest adapter)."""
    return next((f for f in sorted(files) if _pytest_collects(f) and scan.is_file(f)), None)


def _pytest_collects(path: str) -> bool:
    """A name pytest collects by default, also ``test_.py`` and ``_test.py``, which :func:`is_test_file` does not name."""
    return any(fnmatch.fnmatchcase(posixpath.basename(path), pattern) for pattern in DEFAULT_TEST_FILES)
