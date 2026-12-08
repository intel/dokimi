# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): no new test module imports from another test module.

A helper or fixture two test files need goes in ``tests/support/<topic>.py`` (plain helper) or
``tests/conftest.py`` (fixture). Importing it from ``test_repo_run.py`` couples every importer to that
file's name and private ``_helpers``, and a re-imported fixture needs ``# noqa: F811`` where a test uses it.

Ratchet like scripts/check_growth.py: per-file counts of ``from test_x import ...`` /
``from tests.test_x import ...`` may only shrink.

    python scripts/check_test_cross_imports.py [--root dokimi/] [--baseline scripts/test_cross_imports_baseline.json] [--update]
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path


def count(root: Path) -> dict[str, list[tuple[int, str]]]:
    tests = root / "tests"
    modules = {p.stem for p in tests.glob("test_*.py")}
    found: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(tests.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                target = node.module.split(".")[-1]
                if target in modules and target != path.stem:
                    names = ", ".join(a.name for a in node.names)
                    found.setdefault(f"tests/{path.name}", []).append((node.lineno, f"{target}: {names}"))
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name("test_cross_imports_baseline.json"))
    ap.add_argument("--update", action="store_true", help="lower or drop entries; never raises")
    args = ap.parse_args(argv)
    found = count(args.root)
    base: dict[str, int] = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    if args.update:
        new = {f: min(len(v), base.get(f, len(v))) for f, v in found.items()} if base else {f: len(v) for f, v in found.items()}
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    failed = 0
    for file, hits in found.items():
        if len(hits) > base.get(file, 0):
            failed += 1
            for line, what in hits:
                print(f"::error file=dokimi/{file},line={line}::imports {what} from another test module "
                      f"({len(hits)} such imports, baseline {base.get(file, 0)}). Move the helper to "
                      f"tests/support/<topic>.py, or the fixture to tests/conftest.py, and import it from there.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
