# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A JSON or YAML parse of a file is not left to raise RecursionError.

``json.loads`` and ``yaml.safe_load`` raise RecursionError (not a ValueError) on input nested past the
interpreter's limit, so a reader whose ``try`` catches only ValueError / OSError / YAMLError ends in a traceback
and exit 5 (#1645, merged #1650, open #1666, #1685; #1681 does the same for YAML). ``dokimi.files.read_json_input``
already refuses it for a file; text already read needs its own ``except RecursionError``.

Flags, in ``dokimi/dokimi/``, a call of ``json.load(s)`` or ``yaml.safe_load/load/full_load`` inside a ``try``
when no enclosing ``try`` (up to its function) has a handler naming ``RecursionError`` or a class above it
(``RuntimeError``, ``Exception``, ``BaseException``). A parse with no enclosing ``try`` at all is not seen
(known limit). Ratchet: a file's count may only shrink. An in-memory or trusted document
(a cache, a model's reply) says so with ``# deep-ok: <reason>`` on the call's line.

    python scripts/check_deep_parse.py [--root dokimi/] [--baseline scripts/deep_parse_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import ratchet_main  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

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


# RecursionError and the built-in classes above it: a handler for any of them stops the traceback
CATCHES_RECURSION = {"RecursionError", "RuntimeError", "Exception", "BaseException"}


def _catches_recursion(t: ast.Try) -> bool:
    return any(CATCHES_RECURSION & _handler_names(h) for h in t.handlers)


def _runs_now(node: ast.AST) -> list[ast.AST] | None:
    """The children of a def, lambda or generator expression that run where it stands (None for any other node).

    A def's decorators, defaults and annotations run where the def is, and its body later, outside this try;
    a generator runs only its first ``in`` when it is made and the rest when it is consumed, which may be under
    another try. A class body runs where the class statement is, so it is not listed here."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        body = node.body if isinstance(node.body, list) else [node.body]
        return [c for c in ast.iter_child_nodes(node) if c not in body]
    if isinstance(node, ast.GeneratorExp):
        return [node.generators[0].iter]
    return None


def _later(node: ast.AST, now: list[ast.AST]) -> list[ast.AST]:
    return [c for c in ast.iter_child_nodes(node) if c not in now]


def sites(path: Path) -> list[int]:
    """Parse calls inside at least one ``try`` body where no enclosing ``try`` catches RecursionError.

    Only the ``try`` bodies between the call and its function count: an inner handler protects the call
    even when an outer one does not, and a ``try`` around a ``def`` does not protect its body at run time
    (it does protect the def's decorators and defaults, and a class body)."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    found: set[int] = set()

    def visit(node: ast.AST, in_try: bool, protected: bool) -> None:
        if isinstance(node, ast.Call) and _call_name(node) in PARSERS and in_try and not protected \
                and not WAIVER.search(lines[node.lineno - 1]):
            found.add(node.lineno)
        now = _runs_now(node)
        if now is not None:
            for part in now:  # a generator's first ``in`` is a grandchild, so these are visited by name
                visit(part, in_try, protected)
            for part in _later(node, now):  # runs later, outside this try
                visit(part, False, False)
            return
        if isinstance(node, (ast.Try, ast.TryStar)):
            inner = protected or _catches_recursion(node)
            for stmt in node.body:
                visit(stmt, True, inner)
            for part in (*node.handlers, *node.orelse, *node.finalbody):
                visit(part, in_try, protected)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_try, protected)

    visit(ast.parse(text), False, False)
    return sorted(found)


def scan(root: Path) -> dict[str, list[int]]:
    out = {}
    for p in sorted((root / "dokimi").rglob("*.py")):
        s = sites(p)
        if s:
            out[p.relative_to(root).as_posix()] = s
    return out


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("deep_parse_baseline.json", scan, describe, argv)


def describe(file: str, hit: int) -> tuple[int, str, str]:
    return (hit, "This reads JSON or YAML and would crash on a file nested very deeply",
            "read the file with dokimi.files.read_json_input(path); for text already read, catch RecursionError "
            "next to the parse and turn it into this caller's own refusal, as it does for a malformed document")


if __name__ == "__main__":
    sys.exit(main())
