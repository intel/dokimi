# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): a module-level function of the package that only tests call.

Nine such helpers were deleted by hand in #1686. This finds more deterministically.

A candidate is a module-level ``def`` in ``dokimi/dokimi/`` (not private ``_x``, not a dunder, not decorated
with a registry/route/fixture decorator, not named in its module's ``__all__``) such that:
  - no other production file (package, cli.py, scripts/, ci/, actions/, .agent-eval/) uses its name,
  - its own module uses it only in its ``def`` (no recursion-free self use, no re-export),
  - it is not mentioned in any doc, YAML or workflow,
  - a test file does use its name.
Name-based, so a same-named function elsewhere hides a candidate (undercounts); functions reached only through
``getattr``/entry points are excluded via ``__all__`` and text mentions.

    python scripts/check_test_only_code.py [--baseline scripts/test_only_code_baseline.txt] [--update]
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[2]  # dokimi/scripts/ -> repo root
PROD_DIRS = ("dokimi/dokimi", "dokimi/scripts", "ci", "actions", ".agent-eval")
PROD_FILES = ("dokimi/cli.py",)
TEXT_EXT = {".md", ".yaml", ".yml", ".toml", ".rst", ".txt", ".json", ".html"}
REGISTRY_DECORATORS = {"register", "fixture", "hookimpl", "lru_cache", "cache", "route", "command", "overload",
                       "contextmanager", "singledispatch", "property"}


def _py_files(root: Path, dirs, files=()):
    out = [root / f for f in files if (root / f).exists()]
    for d in dirs:
        out += sorted((root / d).rglob("*.py"))
    return out


def _names_in_code(path: Path) -> Counter:
    """Identifiers in code tokens only: a mention in a comment or docstring does not keep a function alive."""
    c: Counter = Counter()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8", errors="replace")).readline):
            if tok.type == tokenize.NAME:
                c[tok.string] += 1
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return c


def _words_in_text(path: Path) -> set[str]:
    return set(re.findall(r"[A-Za-z_]\w*", path.read_text(encoding="utf-8", errors="replace")))


def find(root: Path) -> list[str]:
    defs: dict[str, list[tuple[str, int]]] = defaultdict(list)
    own_uses: dict[tuple[str, str], int] = {}
    exported: set[str] = set()
    prod = _py_files(root, PROD_DIRS, PROD_FILES)
    prod_names: dict[Path, Counter] = {p: _names_in_code(p) for p in prod}
    for p in sorted((root / "dokimi" / "dokimi").rglob("*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        rel = p.relative_to(root).as_posix()
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
                exported |= {e.value for e in ast.walk(node.value) if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            name = node.name
            if name.startswith("_"):
                continue
            decos = {d.id if isinstance(d, ast.Name) else d.attr if isinstance(d, ast.Attribute) else "" for d in node.decorator_list}
            decos |= {d.func.id for d in node.decorator_list if isinstance(d, ast.Call) and isinstance(d.func, ast.Name)}
            if decos & REGISTRY_DECORATORS:
                continue
            defs[name].append((rel, node.lineno))
    tests = sorted((root / "dokimi" / "tests").rglob("*.py"))
    test_names: Counter = Counter()
    for p in tests:
        test_names.update(_names_in_code(p))
    doc_words: set[str] = set()
    for p in root.rglob("*"):
        if p.is_file() and p.suffix in TEXT_EXT and ".git" not in p.parts and "node_modules" not in p.parts \
                and "changelog.d" not in p.parts and "research" not in p.parts:
            doc_words |= _words_in_text(p)

    out = []
    for name, sites in defs.items():
        if name in exported or name in doc_words or test_names[name] == 0:
            continue
        defining = {s[0] for s in sites}
        elsewhere = sum(c[name] for p, c in prod_names.items() if p.relative_to(root).as_posix() not in defining)
        inside = sum(c[name] for p, c in prod_names.items() if p.relative_to(root).as_posix() in defining)
        if elsewhere == 0 and inside <= len(sites):  # only the def lines themselves
            for rel, line in sites:
                out.append(f"{rel}:{line}:{name}")
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=REPO_ROOT_DEFAULT)
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name("test_only_code_baseline.txt"))
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    found = find(args.root)
    base = set()
    if args.baseline.exists():
        base = {l.split("#")[0].strip() for l in args.baseline.read_text().splitlines() if l.split("#")[0].strip()}
    key = lambda s: s.split(":")[0] + ":" + s.split(":")[2]  # file:name, so a moved line is not new
    if args.update:
        keep = [s for s in found if key(s) in {key(b) for b in base}] if base else found
        args.baseline.write_text("".join(s + "\n" for s in sorted(keep)))
        return 0
    new = [s for s in found if key(s) not in {key(b) for b in base}]
    for s in new:
        f, n, name = s.split(":")
        print(f"::error file={f},line={n}::{name}() is called only by tests. Delete it (and the tests that only "
              f"exercise it), or call it from production code; if it is an API, list it in the module's __all__.")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
