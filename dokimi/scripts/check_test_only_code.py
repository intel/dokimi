# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A module-level function of the package that only tests call.

Nine such helpers were deleted by hand in #1686. This finds more deterministically.

A candidate is a module-level ``def`` in ``dokimi/dokimi/`` (not private ``_x``, not a dunder, not decorated
with a registry/route/fixture decorator, not named in its module's ``__all__``) such that:
  - no other production file (package, cli.py, scripts/, ci/, actions/, .agent-eval/) uses its name,
  - its own module uses it only in its ``def`` (no recursion-free self use, no re-export),
  - it is not mentioned in any doc, YAML or workflow (a changelog fragment counts as the CHANGELOG.md it becomes),
  - a test file does use its name.
Name-based, so a same-named function elsewhere hides a candidate (undercounts); functions reached only through
``getattr``/entry points are excluded via ``__all__`` and text mentions.

    python scripts/check_test_only_code.py [--baseline scripts/test_only_code_baseline.txt] [--update | --init]
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files  # noqa: E402 - scripts/ is not a package; the shared helpers are imported by path

REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[2]  # dokimi/scripts/ -> repo root
PROD_DIRS = ("dokimi/dokimi", "dokimi/scripts", "ci", "actions", ".agent-eval")
PROD_FILES = ("dokimi/cli.py",)
TEXT_EXT = {".md", ".yaml", ".yml", ".toml", ".rst", ".txt", ".json", ".html"}
BASELINE_NAME = "test_only_code_baseline.txt"
HEADER = "# Copyright (C) 2026 Intel Corporation\n# SPDX-License-Identifier: Apache-2.0\n"
REGISTRY_DECORATORS = {"register", "fixture", "hookimpl", "lru_cache", "cache", "route", "command", "overload",
                       "contextmanager", "singledispatch", "property"}


def _py_files(root: Path, dirs, files=()):
    out = [root / f for f in files if (root / f).exists()]
    for d in dirs:
        out += py_files(root / d)
    return out


def _names_in_code(path: Path) -> Counter:
    """Identifiers in code tokens only: a mention in a comment or docstring does not keep a function alive."""
    text = path.read_text(encoding="utf-8", errors="replace")
    c: Counter = Counter()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NAME:
                c[tok.string] += 1
            elif tok.type == tokenize.STRING and re.match(r"[A-Za-z]*[fF]", tok.string):
                # before 3.12 an f-string is one STRING token: count the names its fields use
                c.update(re.findall(r"[A-Za-z_]\w*", tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # syntax newer than this interpreter (a 3.12 f-string on 3.11): count every word, so a use is never
        # missed; a mention in a comment then keeps a function alive, which only undercounts candidates
        return Counter(re.findall(r"[A-Za-z_]\w*", text))
    return c


def _words_in_text(path: Path) -> set[str]:
    return set(re.findall(r"[A-Za-z_]\w*", path.read_text(encoding="utf-8", errors="replace")))


def _definitions(root: Path) -> tuple[dict[str, list[tuple[str, int]]], set[str]]:
    """Public, undecorated module-level functions of the package, and the names its ``__all__`` lists."""
    defs: dict[str, list[tuple[str, int]]] = defaultdict(list)
    exported: set[str] = set()
    for p in py_files(root / "dokimi" / "dokimi"):
        tree = ast.parse(p.read_text(encoding="utf-8"))  # a SyntaxError stops the scan: see main()
        rel = p.relative_to(root).as_posix()
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] \
                if isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None else []
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):  # =, : list[str] =, +=
                exported |= {e.value for e in ast.walk(node.value) if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_") \
                    and not _decorators(node) & REGISTRY_DECORATORS:
                defs[node.name].append((rel, node.lineno))
    return defs, exported


def _decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    decos = {d.id if isinstance(d, ast.Name) else d.attr if isinstance(d, ast.Attribute) else "" for d in node.decorator_list}
    calls = [d.func for d in node.decorator_list if isinstance(d, ast.Call)]  # @register(...), @plugin.register(...)
    return decos | {f.id if isinstance(f, ast.Name) else f.attr for f in calls if isinstance(f, (ast.Name, ast.Attribute))}


def _text_files(root: Path) -> list[Path]:
    """The repository's own text files: what git tracks, so a run's output, a virtualenv or any other
    untracked file cannot make a name look documented. Outside a git checkout, the tree minus hidden
    directories and ``results/``."""
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--", "."], cwd=root, capture_output=True,
                                check=False)
    except OSError:
        listed = None
    if listed is not None and listed.returncode == 0:
        return [root / n for n in listed.stdout.decode("utf-8", "replace").split("\0") if n]
    return [p for p in root.rglob("*")
            if not any(part.startswith(".") or part == "results" for part in p.relative_to(root).parts[:-1])]


def _doc_words(root: Path, skipped: set[Path]) -> set[str]:
    words: set[str] = set()
    for p in _text_files(root):
        if p.suffix in TEXT_EXT and p.is_file() and "node_modules" not in p.parts \
                and "research" not in p.parts and p.resolve() not in skipped:
            words |= _words_in_text(p)
    return words


def find(root: Path, skip: tuple[Path, ...] = ()) -> list[str]:
    """Candidates as ``file:line:name``. ``skip`` are files left out of the text search: the baseline lists
    every recorded candidate's name, and would otherwise hide each of them as "documented"."""
    skipped = {p.resolve() for p in skip} | {Path(__file__).with_name(BASELINE_NAME).resolve()}
    defs, exported = _definitions(root)
    prod_names = {p.relative_to(root).as_posix(): _names_in_code(p) for p in _py_files(root, PROD_DIRS, PROD_FILES)}
    test_names: Counter = Counter()
    for p in py_files(root / "dokimi" / "tests"):
        test_names.update(_names_in_code(p))
    doc_words = _doc_words(root, skipped)
    out = []
    for name, sites in defs.items():
        if name in exported or name in doc_words or test_names[name] == 0:
            continue
        defining = {s[0] for s in sites}
        elsewhere = sum(c[name] for rel, c in prod_names.items() if rel not in defining)
        inside = sum(c[name] for rel, c in prod_names.items() if rel in defining)
        if elsewhere == 0 and inside <= len(sites):  # only the def lines themselves
            out += [f"{rel}:{line}:{name}" for rel, line in sites]
    return sorted(out)


def _entries(text: str) -> set[str]:
    return {line.split("#")[0].strip() for line in text.splitlines() if line.split("#")[0].strip()}


def _key(s: str) -> str:
    """``file:name``, so a moved line is not new."""
    f, _, name = s.split(":")
    return f"{f}:{name}"


def _known(key: str, keys: set[str], moves: dict[str, str]) -> bool:
    """``key`` is in ``keys`` under its own file or the file it was renamed from (``moves``: ``{new: old}``)."""
    f, name = key.split(":")
    return key in keys or f"{moves.get(f)}:{name}" in keys


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ratchet_common import BaselineError, Finding, base_text, moved_from, publish, repo_path

    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=REPO_ROOT_DEFAULT)
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name(BASELINE_NAME))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="drop entries no longer found; never adds one")
    mode.add_argument("--init", action="store_true", help="write the current candidates (no baseline file yet)")
    args = ap.parse_args(argv)
    if (args.init or args.update) and args.baseline.is_symlink():  # the write would go through it to another file
        ap.error(f"{args.baseline} is a symlink; a baseline must be a regular file")
    try:
        found = find(args.root, skip=(args.baseline,))
    except (OSError, SyntaxError) as e:  # a partial scan must not be checked against, or written as, a baseline
        print(f"::error::{BASELINE_NAME}: cannot scan {args.root}: {e}", file=sys.stderr)
        return 2
    if args.init and args.baseline.exists():
        ap.error(f"{args.baseline} exists; --init is only for a ratchet with no baseline yet, use --update")
    if args.update and not args.baseline.exists():
        ap.error(f"{args.baseline} does not exist; write the first one with --init")
    base = _entries(args.baseline.read_text()) if args.baseline.exists() else set()
    base_keys = {_key(b) for b in base}
    moves = moved_from(args.root)
    where = repo_path(args.baseline)
    if args.init or args.update:
        keep = found if args.init else [s for s in found if _known(_key(s), base_keys, moves)]
        args.baseline.write_text(HEADER + "".join(s + "\n" for s in sorted(keep)))
        return 0
    findings: list[Finding] = []
    for s in found:
        if not _known(_key(s), base_keys, moves):
            f, n, name = s.split(":")
            findings.append(Finding(f, int(n), f"{name}() is used only by tests",
                                    "delete it (and the tests that only exercise it), or call it from production "
                                    "code; if it is a public API, list it in the module's __all__"))
    found_keys = {_key(s) for s in found}
    findings += [Finding(where, 0, f"The list of known old problems still names {k}, which is "
                         "gone or now used by production code", "run this check with --update to drop it, and "
                         "commit the list", baseline="stale") for k in sorted(base_keys - found_keys)]
    try:
        old = base_text(args.baseline)
    except BaselineError as e:
        findings.append(Finding(where, 0, str(e), "make it a regular file", baseline="invalid"))
        old = None
    if old is not None and not args.baseline.exists():
        findings.append(Finding(where, 0, "The list of known old problems exists on the base branch "
                                "and this branch deletes it", "keep the file, even with only its header, so a "
                                "later list cannot start over", baseline="deleted"))
    old_keys = {_key(b) for b in _entries(old)} if old is not None else set()
    added = sorted(k for k in base_keys if not _known(k, old_keys, moves)) if old is not None else []
    findings += [Finding(where, 0, f"The list of known old problems was edited to allow a new one "
                         f"({k}: added to the baseline)", "delete the function or call it from production code "
                         "instead; the list may only shrink", baseline="raised") for k in added]
    publish("test_only_code", len(found), findings)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
