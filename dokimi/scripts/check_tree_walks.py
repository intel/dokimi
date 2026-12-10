# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""No new private copy of the ``onerror`` that raises an unlistable directory's error.

The listings themselves (``os.walk`` with no ``onerror``, ``glob``, ``rglob``) are ``scripts/check_listings.py``'s.
A walk that reports an unlistable directory passes ``onerror=``, and the package grew one private
``def _raise(error): raise error`` per module to do it (#1168, #1207, #1390, #1481, #1505, #1512, #1618).
Flags, per file, in ``dokimi/dokimi/``, a function whose whole body is ``raise <its parameter>``: a copy of
``dokimi.files.raise_unlistable``.

Ratchet: a file's count may only shrink. A copy that must stay says so with ``# walk-ok: <reason>`` on its
``def`` line.

    python scripts/check_tree_walks.py [--root dokimi/] [--baseline scripts/tree_walks_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files, ratchet_main, waived_lines  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

WHAT = "This is a second copy of a helper dokimi already has"
HINT = "delete this copy and pass onerror=dokimi.files.raise_unlistable"
WAIVER = re.compile(r"#\s*walk-ok:\s*\S")


def sites(path: Path) -> list[int]:
    text = path.read_text(encoding="utf-8")
    waived = waived_lines(text, WAIVER)
    out: list[int] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.FunctionDef) and len(node.args.args) == 1:
            body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
            arg = node.args.args[0].arg
            if len(body) == 1 and isinstance(body[0], ast.Raise) and isinstance(body[0].exc, ast.Name) \
                    and body[0].exc.id == arg and path.name != "files.py":
                out.append(node.lineno)
    return [n for n in out if n not in waived]


def scan(root: Path) -> dict[str, list[int]]:
    pkg = root / "dokimi"
    found = {}
    for p in py_files(pkg):
        s = sites(p)
        if s:
            found[p.relative_to(root).as_posix()] = s
    return found


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("tree_walks_baseline.json", scan, describe, argv)


def describe(file: str, hit: int) -> tuple[int, str, str]:
    return hit, WHAT, HINT


if __name__ == "__main__":
    sys.exit(main())
