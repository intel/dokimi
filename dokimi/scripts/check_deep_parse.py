# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A JSON, YAML or TOML parse of a file is not left to raise RecursionError or a plain ValueError.

Two rules, each with its own baseline.

**Deep nesting** (``deep_parse_baseline.json``).
``json.loads``, ``yaml.safe_load`` and ``tomllib.loads`` raise RecursionError (not a ValueError) on input nested past the
interpreter's limit, so a reader whose ``try`` catches only ValueError / OSError / YAMLError ends in a traceback
and exit 5 (#1645, merged #1650, open #1666, #1685; #1681 does the same for YAML). ``dokimi.files.read_json_input``
already refuses it for a file; text already read needs its own ``except RecursionError``.

Flags, in ``dokimi/dokimi/``, a call of ``json.load(s)``, ``yaml.safe_load/load/full_load`` or ``tomllib.load(s)`` inside a ``try``
when no enclosing ``try`` (up to its function) has a handler naming ``RecursionError`` or a class above it
(``RuntimeError``, ``Exception``, ``BaseException``). A parse with no enclosing ``try`` at all is not seen
(known limit). Ratchet: a file's count may only shrink. An in-memory or trusted document
(a cache, a model's reply) says so with ``# deep-ok: <reason>`` on the call's line.

**A number past the digit limit** (``digit_limit_baseline.json``, #2173). ``json.loads``, ``tomllib.loads``, ``yaml.safe_load``
and ``dokimi.yaml_safe.load_no_alias_yaml`` also raise a plain ``ValueError`` (not their decode error) for an integer of more than 4300 digits, so a ``try`` that names only
``JSONDecodeError``, ``TOMLDecodeError``, ``YAMLError`` or ``YamlRefused`` lets it out as a traceback (#2122, #2173).
Flags a parse call inside a ``try`` with a handler naming one of those, when no enclosing ``try`` (up to its function) has a
handler naming ``ValueError`` or a class above it (``Exception``, ``BaseException``, a bare ``except``). Ratchet: a file's
count may only shrink. A document that is not untrusted (dokimi's own files) says so with ``# digits-ok: <reason>`` on the call's line.

    python scripts/check_deep_parse.py [--rule recursion|digits|all] [--root dokimi/] [--baseline scripts/<rule>_baseline.json] [--update]

``--baseline`` needs ``--rule``: the two rules have a baseline each.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files, ratchet_main, waived_lines  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

PARSERS = {("json", "loads"), ("json", "load"), ("yaml", "safe_load"), ("yaml", "load"), ("yaml", "full_load"),
           ("tomllib", "loads"), ("tomllib", "load")}
# dokimi.yaml_safe's loader turns deep nesting into YamlRefused, so only the digit rule reads it; it is called by its bare name
DIGIT_PARSERS = PARSERS | {("", "load_no_alias_yaml"), ("yaml_safe", "load_no_alias_yaml")}
WAIVER = re.compile(r"#\s*deep-ok:\s*\S")
DIGITS_WAIVER = re.compile(r"#\s*digits-ok:\s*\S")
# the decode errors of the three parsers: none of them is what a number past the digit limit raises
DECODE_ERRORS = {"JSONDecodeError", "TOMLDecodeError", "YAMLError", "YamlRefused"}


def _call_name(c: ast.Call) -> tuple[str, str] | None:
    f = c.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        return (f.value.id, f.attr)
    if isinstance(f, ast.Name):
        return ("", f.id)
    return None


def _names_in(expr: ast.AST, tuples: dict[str, ast.AST], seen: frozenset[str] = frozenset()) -> set[str]:
    """The class names an ``except`` expression lists; a module-level name bound to a tuple is read through."""
    out: set[str] = set()
    for n in ast.walk(expr):
        if isinstance(n, ast.Name):
            out.add(n.id)
            if n.id in tuples and n.id not in seen:
                out |= _names_in(tuples[n.id], tuples, seen | {n.id})
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _handler_names(h: ast.ExceptHandler, tuples: dict[str, ast.AST] | None = None) -> set[str]:
    if h.type is None:
        return {"BaseException"}
    return _names_in(h.type, tuples or {})


# RecursionError and the built-in classes above it: a handler for any of them stops the traceback
CATCHES_RECURSION = {"RecursionError", "RuntimeError", "Exception", "BaseException"}
# ValueError and the classes above it
CATCHES_VALUE_ERROR = {"ValueError", "Exception", "BaseException"}


def _catches_recursion(t: ast.Try, tuples: dict[str, ast.AST] | None = None) -> bool:
    return any(CATCHES_RECURSION & _handler_names(h, tuples) for h in t.handlers)


def _catches_value_error(t: ast.Try, tuples: dict[str, ast.AST] | None = None) -> bool:
    return any(CATCHES_VALUE_ERROR & _handler_names(h, tuples) for h in t.handlers)


def _names_decode_error(t: ast.Try, tuples: dict[str, ast.AST] | None = None) -> bool:
    return any(DECODE_ERRORS & _handler_names(h, tuples) for h in t.handlers)


def _any_try(_t: ast.Try, _tuples: dict[str, ast.AST] | None = None) -> bool:
    return True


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


Handlers = Callable[[ast.Try, dict[str, ast.AST] | None], bool]


def sites(path: Path) -> list[int]:
    """Parse calls inside at least one ``try`` body where no enclosing ``try`` catches RecursionError.

    Only the ``try`` bodies between the call and its function count: an inner handler protects the call
    even when an outer one does not, and a ``try`` around a ``def`` does not protect its body at run time
    (it does protect the def's decorators and defaults, and a class body)."""
    return _sites(path, PARSERS, WAIVER, _any_try, _catches_recursion)


def digit_sites(path: Path) -> list[int]:
    """Parse calls inside a ``try`` that names a decode error where no enclosing ``try`` catches ValueError or a class above it.

    The nesting rules are those of :func:`sites`."""
    return _sites(path, DIGIT_PARSERS, DIGITS_WAIVER, _names_decode_error, _catches_value_error)


def _sites(path: Path, parsers: set[tuple[str, str]], waiver: re.Pattern[str], relevant: Handlers,
           protects: Handlers) -> list[int]:
    """The parse calls inside a ``try`` that ``relevant`` picks and that no enclosing ``try`` ``protects`` (a waived line is none)."""
    text = path.read_text(encoding="utf-8")
    waived = waived_lines(text, waiver)
    found: set[int] = set()
    tree = ast.parse(text)
    bound = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))]
    bound += [a.arg for a in ast.walk(tree) if isinstance(a, ast.arg)]
    # ``ERRORS = (ValueError, RecursionError)``, read through only when the name is bound once in the file: a local
    # binding of the same name elsewhere may be the tuple a handler really sees
    tuples = {t.id: stmt.value for stmt in tree.body if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Tuple)
              for t in stmt.targets if isinstance(t, ast.Name) and bound.count(t.id) == 1}

    def visit(node: ast.AST, in_try: bool, protected: bool) -> None:
        if isinstance(node, ast.Call) and _call_name(node) in parsers and in_try and not protected \
                and node.lineno not in waived:
            found.add(node.lineno)
        now = _runs_now(node)
        if now is not None:
            for part in now:  # a generator's first ``in`` is a grandchild, so these are visited by name
                visit(part, in_try, protected)
            for part in _later(node, now):  # runs later, outside this try
                visit(part, False, False)
            return
        if isinstance(node, (ast.Try, ast.TryStar)):
            inner = protected or protects(node, tuples)
            for stmt in node.body:
                visit(stmt, in_try or relevant(node, tuples), inner)
            for part in (*node.handlers, *node.orelse, *node.finalbody):
                visit(part, in_try, protected)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_try, protected)

    visit(tree, False, False)
    return sorted(found)


def _scan(root: Path, found: Callable[[Path], list[int]]) -> dict[str, list[int]]:
    out = {}
    for p in py_files(root / "dokimi"):
        s = found(p)
        if s:
            out[p.relative_to(root).as_posix()] = s
    return out


def scan(root: Path) -> dict[str, list[int]]:
    return _scan(root, sites)


def scan_digits(root: Path) -> dict[str, list[int]]:
    return _scan(root, digit_sites)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--rule", choices=("recursion", "digits", "all"), default="all")
    own, rest = ap.parse_known_args(argv)
    # ratchet_main's argparse takes any prefix of --baseline down to --b, with or without "=value"
    if own.rule == "all" and any(len(n) > 2 and "--baseline".startswith(n) for n in (a.split("=")[0] for a in rest)):
        ap.error("--baseline names one rule's baseline: pass --rule recursion or --rule digits")
    codes = []
    if own.rule in ("recursion", "all"):
        codes.append(ratchet_main("deep_parse_baseline.json", scan, describe, rest))
    if own.rule in ("digits", "all"):
        codes.append(ratchet_main("digit_limit_baseline.json", scan_digits, describe_digits, rest))
    return max(codes)


def describe(file: str, hit: int) -> tuple[int, str, str]:
    return (hit, "This reads JSON, YAML or TOML and would crash on a file nested very deeply",
            "read a JSON file with dokimi.files.read_json_input(path); otherwise catch RecursionError "
            "next to the parse and turn it into this caller's own refusal, as it does for a malformed document")


def describe_digits(file: str, hit: int) -> tuple[int, str, str]:
    return (hit, "This reads JSON, YAML or TOML and would crash on a number of thousands of digits, which the parser "
            "refuses with a plain ValueError, not its decode error",
            "add ValueError next to the parse's own error, keeping that handler (JSONDecodeError and TOMLDecodeError are "
            "subclasses of ValueError, YAMLError and YamlRefused are not), and turn it into this caller's own refusal; "
            "a document that is not untrusted ends the line with # digits-ok: <reason>")


if __name__ == "__main__":
    sys.exit(main())
