# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""No new test module imports from another test module.

A helper or fixture two test files need goes in ``tests/support/<topic>.py`` (plain helper) or
``tests/conftest.py`` (fixture). Importing it from ``test_repo_run.py`` couples every importer to that
file's name and private ``_helpers``, and a re-imported fixture needs ``# noqa: F811`` where a test uses it.

Counts ``from test_x import ...``, ``from tests.test_x import ...``, ``from tests import test_x`` and
``import test_x`` / ``import tests.test_x``. Ratchet: a file's count may only shrink (scripts/ratchet_common.py).

    python scripts/check_test_cross_imports.py [--root dokimi/] [--baseline scripts/test_cross_imports_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import ratchet_main  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path


def _targets(node: ast.AST) -> list[tuple[str, str]]:
    """``(test module, what is imported)`` for each test-module import ``node`` makes; the caller keeps the ones
    that name a test module that exists."""
    if isinstance(node, ast.Import):  # import test_x / import tests[.sub].test_x
        return [(_local(a.name), a.name) for a in node.names if _local(a.name)]
    if not isinstance(node, ast.ImportFrom):
        return []
    package = node.level or (node.module or "").split(".")[0] == "tests"
    out = []
    if node.module:  # from test_x import ... / from tests[.sub].test_x import ... / from ..test_x import ...
        target = node.module.split(".")[-1] if node.level else _local(node.module)
        if target:
            out.append((target, ", ".join(a.name for a in node.names)))
    if package:  # from tests[.sub] import test_x / from . import test_x
        out += [(a.name, a.name) for a in node.names]
    return out


def _local(dotted: str) -> str:
    """The test module ``dotted`` names when it is ``test_x`` or ``tests[.sub].test_x``; ``vendor.test_x`` is not
    ours."""
    parts = dotted.split(".")
    return parts[-1] if len(parts) == 1 or parts[0] == "tests" else ""


def _test_files(tests: Path) -> list[Path]:
    """Every ``.py`` under ``tests/`` that pytest collects or imports, nested folders included; the fixture
    trees are data, not tests."""
    return sorted(p for p in tests.rglob("*.py") if "fixtures" not in p.relative_to(tests).parts)


def count(root: Path) -> dict[str, list[tuple[int, str]]]:
    tests = root / "tests"
    files = _test_files(tests)
    modules = {p.stem for p in files if p.name.startswith("test_")}
    found: dict[str, list[tuple[int, str]]] = {}
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for target, names in _targets(node):
                if target in modules and target != path.stem:
                    found.setdefault(path.relative_to(root).as_posix(), []).append(
                        (node.lineno, f"{target}: {names}"))
    return found


def describe(file: str, hit: tuple[int, str]) -> tuple[int, str, str]:
    line, what = hit
    return (line, f"This test file imports {what} from another test file",
            "move the helper to tests/support/<topic>.py, or the fixture to tests/conftest.py, and import it from there")


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("test_cross_imports_baseline.json", count, describe, argv)


if __name__ == "__main__":
    sys.exit(main())
