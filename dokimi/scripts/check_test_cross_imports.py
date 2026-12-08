# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): no new test module imports from another test module.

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
    """``(test module, what is imported)`` for each test-module import ``node`` makes."""
    if isinstance(node, ast.Import):
        return [(a.name.split(".")[-1], a.name) for a in node.names]
    if not isinstance(node, ast.ImportFrom) or not node.module:
        return []
    if node.module == "tests":  # from tests import test_x
        return [(a.name, a.name) for a in node.names]
    return [(node.module.split(".")[-1], ", ".join(a.name for a in node.names))]


def count(root: Path) -> dict[str, list[tuple[int, str]]]:
    tests = root / "tests"
    modules = {p.stem for p in tests.glob("test_*.py")}
    found: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(tests.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for target, names in _targets(node):
                if target in modules and target != path.stem:
                    found.setdefault(f"tests/{path.name}", []).append((node.lineno, f"{target}: {names}"))
    return found


def report(file: str, hits, count: int, baseline: int) -> None:
    for line, what in hits:
        print(f"::error file=dokimi/{file},line={line}::imports {what} from another test module "
              f"({count} such imports, baseline {baseline}). Move the helper to "
              f"tests/support/<topic>.py, or the fixture to tests/conftest.py, and import it from there.")


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("test_cross_imports_baseline.json", count, report, argv)


if __name__ == "__main__":
    sys.exit(main())
