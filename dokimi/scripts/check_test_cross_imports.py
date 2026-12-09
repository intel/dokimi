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


def _find(base: Path, parts: list[str]) -> Path | None:
    """What ``parts`` names under ``base`` the way Python picks it: a regular package (has ``__init__.py``) before a
    ``.py`` module of the same name, a module before a namespace package (a plain directory). A directory is
    returned for a package, a file for a module, ``None`` when nothing is there."""
    target = base.joinpath(*parts)
    if (target / "__init__.py").is_file():
        return target
    if target.with_suffix(".py").is_file():
        return target.with_suffix(".py")
    return target if target.is_dir() else None


def _origin(parts: list[str], level: int, path: Path, tests: Path, by_stem: dict[str, Path]) -> tuple[Path, list[str]] | None:
    """The folder and the remaining dotted path an import starts from, or ``None`` when it is not ours:
    ``tests.a.b`` starts at ``tests/``, ``..a`` at the importing file's grandparent, and a bare ``test_x`` at the
    importing file's folder, then ``tests/``, then any folder under ``tests/`` that has a ``test_x.py`` (pytest
    puts every folder that is not a package on ``sys.path``). ``vendor.test_x`` is not ours."""
    if level:
        base = path.parent
        for _ in range(level - 1):
            base = base.parent
        return base, parts
    if parts and parts[0] == "tests":
        return tests, parts[1:]
    if len(parts) == 1:
        for base in (path.parent, tests):  # a namespace package (plain folder) does not stop the search
            found = _find(base, parts)
            if found and (found.is_file() or (found / "__init__.py").is_file()):
                return base, parts
        if parts[0] in by_stem:
            return by_stem[parts[0]].parent, parts
        for base in (path.parent, tests):
            if _find(base, parts):
                return base, parts
    return None


def _candidates(node: ast.AST, path: Path, tests: Path, by_stem: dict[str, Path]) -> list[tuple[Path, str]]:
    """``(file the import reads, what is imported)`` for each import ``node`` makes. The caller keeps the files
    that are test modules."""
    if isinstance(node, ast.Import):  # import test_x / import tests[.sub].test_x
        out = []
        for a in node.names:
            start = _origin(a.name.split("."), 0, path, tests, by_stem)
            found = _find(*start) if start else None
            if found and found.is_file():
                out.append((found, a.name))
        return out
    if not isinstance(node, ast.ImportFrom):
        return []
    start = _origin(node.module.split(".") if node.module else [], node.level, path, tests, by_stem)
    found = _find(*start) if start else None
    if found is None:
        return []
    if found.is_file():  # from test_x import ...: the names are not modules
        return [(found, ", ".join(a.name for a in node.names))]
    # from tests[.sub] import test_x / from . import test_x: the names are modules of the package
    subs = [(_find(found, [a.name]), a.name) for a in node.names]
    return [(f, name) for f, name in subs if f is not None and f.is_file()]


def _test_files(tests: Path) -> list[Path]:
    """Every ``.py`` under ``tests/`` that pytest collects or imports, nested folders included; the fixture
    trees are data, not tests."""
    return sorted(p for p in tests.rglob("*.py") if "fixtures" not in p.relative_to(tests).parts)


def count(root: Path) -> dict[str, list[tuple[int, str]]]:
    tests = root / "tests"
    files = _test_files(tests)
    modules = {p for p in files if p.name.startswith("test_")}
    by_stem: dict[str, Path] = {}
    for p in sorted(modules, key=lambda m: (len(m.parts), m.parts)):
        by_stem.setdefault(p.stem, p)
    found: dict[str, list[tuple[int, str]]] = {}
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for target, names in _candidates(node, path, tests, by_stem):
                if target in modules and target != path:
                    found.setdefault(path.relative_to(root).as_posix(), []).append(
                        (node.lineno, f"{target.stem}: {names}"))
    return found


def describe(file: str, hit: tuple[int, str]) -> tuple[int, str, str]:
    line, what = hit
    return (line, f"This test file imports {what} from another test file",
            "move the helper to tests/support/<topic>.py, or the fixture to tests/conftest.py, and import it from there")


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("test_cross_imports_baseline.json", count, describe, argv)


if __name__ == "__main__":
    sys.exit(main())
