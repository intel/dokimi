# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): a walk of a user's tree may not leave out a directory it cannot list.

``os.walk`` with no ``onerror`` and ``Path.rglob`` skip an unlistable directory and describe a smaller tree
(#1168, fixed one site at a time: #1207, #1390, #1481, #1505, #1512, #1618, then open #1635 #1636 #1638 #1639).
Flags, per file, in ``dokimi/dokimi/``:

  walk      ``os.walk(...)`` with no ``onerror=``
  rglob     ``.rglob(...)`` (silently skips an unlistable directory; there is no onerror)
  callback  a function whose whole body is ``raise <its parameter>``: a private copy of ``files.raise_unlistable``

Ratchet: a file's count may only shrink. A site that must tolerate an unlistable directory (cleanup of
a tree dokimi itself made) says so with ``# walk-ok: <reason>`` on the call's line.

    python scripts/check_tree_walks.py [--root dokimi/] [--baseline scripts/tree_walks_baseline.json] [--update]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

HINT = {
    "walk": "pass onerror=dokimi.files.raise_unlistable (or collect with onerror=failed.append and report them), "
            "or use dokimi.files.walk_tree(root)",
    "rglob": "use dokimi.files.walk_tree(root), which raises InputError naming the directory it cannot list",
    "callback": "delete this copy and use dokimi.files.raise_unlistable",
}
WAIVER = re.compile(r"#\s*walk-ok:\s*\S")


def sites(path: Path) -> list[tuple[int, str]]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == "walk" and isinstance(f.value, ast.Name) and f.value.id == "os":
                if not any(k.arg == "onerror" for k in node.keywords):
                    out.append((node.lineno, "walk"))
            elif isinstance(f, ast.Attribute) and f.attr == "rglob":
                out.append((node.lineno, "rglob"))
        elif isinstance(node, ast.FunctionDef) and len(node.args.args) == 1:
            body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
            arg = node.args.args[0].arg
            if len(body) == 1 and isinstance(body[0], ast.Raise) and isinstance(body[0].exc, ast.Name) \
                    and body[0].exc.id == arg and path.name != "files.py":
                out.append((node.lineno, "callback"))
    return [(n, k) for n, k in out if not WAIVER.search(lines[n - 1])]


def scan(root: Path) -> dict[str, list[tuple[int, str]]]:
    pkg = root / "dokimi"
    found = {}
    for p in sorted(pkg.rglob("*.py")):
        s = sites(p)
        if s:
            found[p.relative_to(root).as_posix()] = s
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name("tree_walks_baseline.json"))
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    found = scan(args.root)
    base: dict[str, int] = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    if args.update:
        new = {f: (min(len(v), base[f]) if f in base else (len(v) if not base else len(v))) for f, v in found.items()}
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    failed = False
    for file, hits in found.items():
        if len(hits) > base.get(file, 0):
            failed = True
            for line, kind in hits:
                print(f"::error file=dokimi/{file},line={line}::{kind}: {HINT[kind]} "
                      f"({len(hits)} sites in this file, baseline {base.get(file, 0)})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
