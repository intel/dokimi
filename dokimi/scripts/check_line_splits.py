# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A module that reads Markdown line numbers does not count lines with ``str.splitlines``.

markdown-it-py's ``token.map`` and ``dokimi.markdown_blocks`` end a line at CR LF, CR and LF only. ``str.splitlines``
also ends one at a form feed, a vertical tab, U+001C to U+001E, U+0085, U+2028 and U+2029, so a number or index taken
from it points at another line after one of those (#2237, #2289). ``dokimi.markdown_blocks.lines`` counts as they do.

Flags, in ``dokimi/dokimi/`` and ``dokimi/scripts/``, each ``.splitlines(`` call in a module that imports
``markdown_it`` or ``dokimi.markdown_blocks``. Ratchet: a file's count may only shrink. A call whose line numbers never
meet Markdown's says so with ``# lines-ok: <reason>`` on the line of ``.splitlines`` or of the call's closing parenthesis.

    python scripts/check_line_splits.py [--root dokimi/] [--baseline scripts/line_splits_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files, ratchet_main, waived_lines  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

WAIVER = re.compile(r"#\s*lines-ok:\s*\S")
SOURCES = ("markdown_it", "dokimi.markdown_blocks")  # where a module gets Markdown line numbers from


def _imported(node: ast.AST, package: tuple[str, ...]) -> list[str]:
    """The dotted names an import statement brings in (``from a import b`` gives ``a.b``), a relative one resolved
    from ``package``, the package of the module that holds it."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = package[:len(package) - node.level + 1] if node.level else ()
        return [".".join([*base, *([node.module] if node.module else []), alias.name]) for alias in node.names]
    return []


def sites(path: Path, root: Path) -> list[int]:
    """The line of each ``.splitlines(`` call in ``path``, a file under ``root``, none when the module imports no
    Markdown reader."""
    text = path.read_text(encoding="utf-8")
    nodes = list(ast.walk(ast.parse(text)))
    package = path.relative_to(root).parts[:-1]
    if not any(name == s or name.startswith(s + ".")
               for n in nodes for name in _imported(n, package) for s in SOURCES):
        return []
    waived = waived_lines(text, WAIVER)
    calls = (n for n in nodes if isinstance(n, ast.Call))
    return sorted(c.func.end_lineno or c.lineno for c in calls
                  if isinstance(c.func, ast.Attribute) and c.func.attr == "splitlines"
                  and not waived & {c.func.end_lineno, c.end_lineno})


def scan(root: Path) -> dict[str, list[int]]:
    found = {}
    for top in ("dokimi", "scripts"):
        for p in py_files(root / top):
            s = sites(p, root)
            if s:
                found[p.relative_to(root).as_posix()] = s
    return found


def describe(file: str, hit: object) -> tuple[int, str, str]:
    return (hit if isinstance(hit, int) else 0, "This module reads Markdown line numbers and splits lines with "
            "str.splitlines(), which also ends a line at a form feed and U+2028 where Markdown does not",
            "split with dokimi.markdown_blocks.lines, or end the line with `# lines-ok: <reason>` when its line numbers "
            "never meet Markdown's")


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("line_splits_baseline.json", scan, describe, argv)


if __name__ == "__main__":
    sys.exit(main())
