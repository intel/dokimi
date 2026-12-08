# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): a JSON or YAML parse of a file is not left to raise RecursionError.

``json.loads`` and ``yaml.safe_load`` raise RecursionError (not a ValueError) on input nested past the
interpreter's limit, so a reader whose ``try`` catches only ValueError / OSError / YAMLError ends in a traceback
and exit 5 (#1645, merged #1650, open #1666, #1685; #1681 does the same for YAML). ``dokimi.files.read_json_input``
already refuses it, and so would the proposed ``files.parse_json_text`` for text already read.

Flags, in ``dokimi/dokimi/``, a ``try`` whose body calls ``json.load(s)`` or ``yaml.safe_load/load/full_load``
and whose handlers name neither ``RecursionError`` nor ``BaseException``. A parse with no enclosing ``try``
at all is not seen (known limit). Ratchet: a file's count may only shrink. An in-memory or trusted document
(a cache, a model's reply) says so with ``# deep-ok: <reason>`` on the call's line.

    python scripts/check_deep_parse.py [--root dokimi/] [--baseline scripts/deep_parse_baseline.json] [--update]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

PARSERS = {("json", "loads"), ("json", "load"), ("yaml", "safe_load"), ("yaml", "load"), ("yaml", "full_load")}
WAIVER = re.compile(r"#\s*deep-ok:\s*\S")
NAME = "scripts/deep_parse_baseline.json"


def _call_name(c: ast.Call) -> tuple[str, str] | None:
    f = c.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        return (f.value.id, f.attr)
    return None


def _handler_names(h: ast.ExceptHandler) -> set[str]:
    out: set[str] = set()
    if h.type is None:
        out.add("BaseException")
    else:
        for n in ast.walk(h.type):
            if isinstance(n, ast.Name):
                out.add(n.id)
            elif isinstance(n, ast.Attribute):
                out.add(n.attr)
    return out


def sites(path: Path) -> list[int]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    tree = ast.parse(text)
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        if any({"RecursionError", "BaseException"} & _handler_names(h) for h in node.handlers):
            continue
        for stmt in node.body:
            for c in ast.walk(stmt):
                if isinstance(c, ast.Call) and _call_name(c) in PARSERS:
                    if not WAIVER.search(lines[c.lineno - 1]):
                        found.add(c.lineno)
    return sorted(found)


def scan(root: Path) -> dict[str, list[int]]:
    out = {}
    for p in sorted((root / "dokimi").rglob("*.py")):
        s = sites(p)
        if s:
            out[p.relative_to(root).as_posix()] = s
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name("deep_parse_baseline.json"))
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    found = scan(args.root)
    base: dict[str, int] = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    if args.update:
        new = {f: (min(len(v), base[f]) if f in base else len(v)) for f, v in found.items()}
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    failed = False
    for file, hits in found.items():
        if len(hits) > base.get(file, 0):
            failed = True
            for n in hits:
                print(f"::error file=dokimi/{file},line={n}::JSON/YAML parse whose try does not catch RecursionError "
                      f"({len(hits)} in this file, baseline {base.get(file, 0)}). Read the file with "
                      f"dokimi.files.read_json_input(path), or parse text already read with "
                      f"dokimi.files.parse_json_text(text); add RecursionError to this handler only if the caller "
                      f"turns it into its own refusal.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
