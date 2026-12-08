# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Built-in test runners explicitly named by GitHub Actions or by standalone test modules."""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Callable, Iterator
from typing import Any

import yaml

from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.workflows import runnable

from .files import is_generated, is_test_file

_WORDS = re.compile(r"[\w./:@=,+-]+(?:[ \t]+[\w./:@=,+-]+)*")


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


def _python_test(scan: Scan, words: list[str], uv_run: bool, directory: str) -> bool:
    if words and re.fullmatch(r"python(?:3(?:\.\d+)?)?", words[0]):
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


def _after_uv_options(words: list[str]) -> list[str] | None:
    """The command after the options of ``uv run`` (``uv run --frozen --with x python -m unittest``), or None when an
    option moves the working directory."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        option = words[i].split("=", 1)[0]
        if option in _UV_MOVING_OPTIONS:
            return None
        i += 2 if option in _UV_VALUE_OPTIONS and "=" not in words[i] else 1
    return words[i:]


def _runner(scan: Scan, command: str, directory: str) -> tuple[str, str] | None:
    command = command.strip()
    if not _WORDS.fullmatch(command):
        return None
    words = command.split()
    if any(arg in {"-h", "--help", "--version"} for arg in words):
        return None
    uv_run = words[:2] == ["uv", "run"]
    if uv_run:
        command_words = _after_uv_options(words[2:])
        if command_words is None:
            return None
        words = command_words
    if words[:2] == ["node", "--test"]:
        return "node", "node --test"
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
            if isinstance(step.get("run"), str) and isinstance(directory, str) and step.get("shell", "bash") in (
                "bash", "sh", "pwsh", "powershell", "cmd"
            ):
                yield step["run"], posixpath.normpath(directory)


def _workflow_runners(scan: Scan) -> Iterator[tuple[str, str, str, str]]:
    """Yield ecosystem, workflow, runner and working directory. The commands are never executed."""
    paths = runnable(scan)
    scan.preload(paths)  # mutation-ok[delete-statement]: one fetch for all; ``scan.text`` reads the same without it
    for path in paths:
        try:
            workflow = yaml.safe_load(scan.text(path))
        except (yaml.YAMLError, ValueError, RecursionError):
            continue
        for command, directory in _steps(_mapping(workflow)):
            if directory not in scan.dir_set or not re.fullmatch(r"[\w./-]+", directory):
                continue
            if runner := _runner(scan, command, directory):
                yield runner[0], path, runner[1], directory


_NODE_IMPORT_BINDING = r"(?:[\w$]+|(?:[\w$]+\s*,\s*)?(?:\{[\w\s,$]{1,4096}\}|\*\s+as\s+[\w$]+))"
_NODE_TEST_IMPORT = re.compile(
    rf"""(?<![.\w$])(?:import\s+{_NODE_IMPORT_BINDING}\s+from\s*['"]node:test['"]|require\s*\(\s*['"]node:test['"]\s*\))"""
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


def test_runners(scan: Scan, roots: list[str], covered: frozenset[str]) -> Iterator[tuple[str, str, str, str]]:
    """The test runners of the project roots not in ``covered`` (the roots that already have a test check): a
    workflow step's runner, then, for a root still without one, a standalone test module. Each root is decided on its
    own, so a check in one root does not hide the runner of another."""

    def root_of(path: str) -> str:
        return max((r for r in roots if path == r or path.startswith(r + "/")), key=len, default=".")

    workflows = [w for w in _workflow_runners(scan) if root_of(w[3]) not in covered]
    yield from workflows
    covered = covered | {root_of(w[3]) for w in workflows}
    candidates = [f for f in scan.files if is_test_file(f) and not is_generated(f)]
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
                yield ecosystem, evidence, runner, directory
