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


def _runner(scan: Scan, command: str, directory: str) -> tuple[str, str] | None:
    command = command.strip()
    if not _WORDS.fullmatch(command):
        return None
    words = command.split()
    if any(arg in {"-h", "--help", "--version"} for arg in words):
        return None
    uv_run = words[:2] == ["uv", "run"]
    if uv_run:
        words = words[2:]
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
    from pygments.token import Keyword, Name

    # Only a real import/require token qualifies. A quoted example, template string or comment cannot declare a runner.
    # mutation-ok[drop-clause]: a string or comment token holding just the bare word is never followed by the import
    return any(value in ("import", "require") and (token in Keyword or token in Name)
               and _NODE_TEST_IMPORT.match(text, offset) is not None
               for offset, token, value in JavascriptLexer().get_tokens_unprocessed(text))


def _first_test(scan: Scan, paths: list[str], uses_runner: Callable[[str], bool]) -> str | None:
    """Fetch candidates in small batches on a blob-less clone and stop once the runner is verified."""
    for start in range(0, len(paths), 32):  # mutation-ok[bump-int]: the batch size only sets how many are fetched at once
        batch = paths[start:start + 32]  # mutation-ok[bump-int]: as above
        scan.preload(batch)  # mutation-ok[delete-statement]: ``scan.text`` reads the same without it
        for path in batch:
            if uses_runner(scan.text(path)):
                return path
    return None


def test_runners(scan: Scan, roots: list[str]) -> Iterator[tuple[str, str, str, str]]:
    workflows = list(_workflow_runners(scan))
    if workflows:
        yield from workflows
        return
    candidates = [f for f in scan.files if is_test_file(f) and not is_generated(f)]
    groups: dict[str, list[str]] = {}  # the candidates under each deepest project root, so each root has its own check
    for f in candidates:
        groups.setdefault(max((r for r in roots if f.startswith(r + "/")), key=len, default="."), []).append(f)
    for ecosystem, runner, suffixes, predicate in (
        ("python", "unittest", (".py",), _unittest_script), ("node", "node:test", (".js", ".mjs", ".cjs"), _node_test_script)
    ):
        for directory in sorted(groups):
            evidence = _first_test(scan, [f for f in groups[directory] if f.endswith(suffixes)], predicate)
            if evidence:
                yield ecosystem, evidence, runner, directory
