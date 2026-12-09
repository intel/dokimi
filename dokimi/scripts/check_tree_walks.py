# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A walk of a user's tree may not leave out a directory it cannot list.

``os.walk`` with no ``onerror`` and ``Path.rglob`` skip an unlistable directory and describe a smaller tree
(#1168, fixed one site at a time: #1207, #1390, #1481, #1505, #1512, #1618, then open #1635 #1636 #1638 #1639).
Flags, per file, in ``dokimi/dokimi/``:

  walk      ``os.walk(...)`` with no error handler (``onerror=`` or the third positional argument), or ``None``
  rglob     ``.rglob(...)`` (silently skips an unlistable directory; there is no onerror)
  callback  a function whose whole body is ``raise <its parameter>``: a private copy of ``files.raise_unlistable``

Ratchet: a file's count may only shrink. A site that must tolerate an unlistable directory (cleanup of
a tree dokimi itself made) says so with ``# walk-ok: <reason>`` on the call's line.

    python scripts/check_tree_walks.py [--root dokimi/] [--baseline scripts/tree_walks_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files, ratchet_main, waived_lines  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

WHAT = {
    "walk": "This folder scan skips a folder it cannot open without saying so",
    "rglob": "This folder search skips a folder it cannot open without saying so",
    "callback": "This is a second copy of a helper dokimi already has",
}
HINT = {
    "walk": "pass onerror=dokimi.files.raise_unlistable, or use dokimi.files.walk_tree(root)",
    "rglob": "use dokimi.files.walk_tree(root), which reports the folder it cannot open",
    "callback": "delete this copy and use dokimi.files.raise_unlistable",
}
WAIVER = re.compile(r"#\s*walk-ok:\s*\S")


def _has_onerror(call: ast.Call) -> bool:
    """``os.walk(top, topdown, onerror, followlinks)``: the handler is the ``onerror=`` keyword or the third
    positional argument, and an explicit ``None`` is no handler."""
    handler = next((k.value for k in call.keywords if k.arg == "onerror"), None)
    if handler is None and len(call.args) >= 3:
        handler = call.args[2]
    if handler is None and any(k.arg is None for k in call.keywords):
        return True  # **kwargs may carry it; give the benefit of the doubt
    return handler is not None and not (isinstance(handler, ast.Constant) and handler.value is None)


def sites(path: Path) -> list[tuple[int, str]]:
    text = path.read_text(encoding="utf-8")
    waived = waived_lines(text, WAIVER)
    out: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == "walk" and isinstance(f.value, ast.Name) and f.value.id == "os":
                if not _has_onerror(node):
                    out.append((node.lineno, "walk"))
            elif isinstance(f, ast.Attribute) and f.attr == "rglob":
                out.append((node.lineno, "rglob"))
        elif isinstance(node, ast.FunctionDef) and len(node.args.args) == 1:
            body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
            arg = node.args.args[0].arg
            if len(body) == 1 and isinstance(body[0], ast.Raise) and isinstance(body[0].exc, ast.Name) \
                    and body[0].exc.id == arg and path.name != "files.py":
                out.append((node.lineno, "callback"))
    return [(n, k) for n, k in out if n not in waived]


def scan(root: Path) -> dict[str, list[tuple[int, str]]]:
    pkg = root / "dokimi"
    found = {}
    for p in py_files(pkg):
        s = sites(p)
        if s:
            found[p.relative_to(root).as_posix()] = s
    return found


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("tree_walks_baseline.json", scan, describe, argv)


def describe(file: str, hit: tuple[int, str]) -> tuple[int, str, str]:
    line, kind = hit
    return line, WHAT[kind], HINT[kind]


if __name__ == "__main__":
    sys.exit(main())
