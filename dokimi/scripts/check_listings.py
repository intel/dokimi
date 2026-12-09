# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Every directory listing in ``dokimi/`` reports a directory it cannot list (#1620).

``Path.glob``, ``rglob`` and ``os.walk`` with no ``onerror`` skip a directory they cannot list without
an error, so the caller works on a smaller tree. This walks every ``*.py`` under the package and finds
a site, which is a call of one of these shapes:

* ``os.walk(...)`` or ``os.fwalk(...)`` with no ``onerror`` (keyword, or the third positional argument) or a
  literal ``None`` there (a name that only holds ``None`` at run time is not seen); the call is also seen
  through ``import os as x`` and through ``from os import walk`` or ``fwalk`` (``as`` included), an import binding only the function or class that holds it and the scopes inside it;
* a method call named ``glob``, ``rglob`` or ``iglob`` on anything (``Path(...).glob(...)``,
  ``root.rglob("*")``, ``glob.glob(...)``, ``glob.iglob(...)``), except on the names ``fnmatch`` and ``re``,
  whose attributes of those names list nothing.

Each site is keyed by its file and the dotted names of the classes and functions around it (``A.run`` for
a method, ``outer.inner`` for a nested function, ``<module>`` at module level). A site passes when
``scripts/listing_baseline.txt`` has a row ``path | scope | reason`` for it; a scope with two sites needs
two rows. When a scope has more sites than rows, the baseline cannot tell which one is new, so the check
prints every site of the scope with ``N row(s) for M sites``. A new site passes by one of these ways out:

* walk with an ``onerror=`` that reports the directory;
* list through the helpers of ``dokimi/digest_entries.py`` (``listed_entries``, ``children_matching``,
  ``pack_files``), which are not of the shapes above;
* add the row with its reason, in the PR, for review.

A reason starts with one of the labels ``handled:``, ``benign (own directory):``,
``benign (no result changes):``, ``benign (package directory):``, ``unclear:`` or ``bug:`` and then says what
the code does. The list only shrinks: a row whose site is gone fails the check, which names the row to
delete, and ``BASELINE_ROWS`` below is lowered with it (raised, in plain sight, with a new row).

Not covered: ``iterdir`` and ``scandir``, ``Path.walk()`` (Python 3.12 and later, and the package supports
3.11, and a ``.walk(`` method name is also ``ast.walk``), a directory without search permission, an
``except OSError: return False`` around a listing, and ``shutil.rmtree(..., ignore_errors=True)``::

    python scripts/check_listings.py [PATH ...]   # default: the dokimi package; exit 1 on a finding
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "dokimi"
BASELINE = Path(__file__).resolve().parent / "listing_baseline.txt"
BASELINE_ROWS = 17

LABELS = (
    "handled:",
    "benign (own directory):",
    "benign (no result changes):",
    "benign (package directory):",
    "unclear:",
    "bug:",
)
_LISTING_NAMES = frozenset({"glob", "rglob", "iglob"})
_WALK_NAMES = frozenset({"walk", "fwalk"})
_NOT_LISTINGS = frozenset({"fnmatch", "re"})
_ADVICE = (
    "Walk with an onerror= that reports the directory, list through the helpers of dokimi/digest_entries.py "
    "(listed_entries, children_matching, pack_files), or add a row `path | function | reason` to "
    "scripts/listing_baseline.txt, with a reason that starts with one of: " + ", ".join(LABELS) + "."
)

Site = tuple[str, int, str, str]


def _os_names(scope: ast.AST, outer: tuple[set[str], set[str]] = (set(), set())) -> tuple[set[str], set[str]]:
    """``outer`` plus the names an import in this scope's own body binds to the ``os`` module or to its ``walk`` or ``fwalk``.

    A nested function or class has its own scope, so an import there is seen only inside it.
    """
    modules = {"os"} | outer[0]
    walks = set(outer[1])
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Import):
            modules |= {alias.asname for alias in node.names if alias.name == "os" and alias.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and not node.level:
            walks |= {alias.asname or alias.name for alias in node.names if alias.name in _WALK_NAMES}
        pending.extend(ast.iter_child_nodes(node))
    return modules, walks


def _is_site(call: ast.Call, os_modules: set[str], os_walks: set[str]) -> bool:
    func = call.func
    walks = (
        isinstance(func, ast.Attribute)
        and func.attr in _WALK_NAMES
        and isinstance(func.value, ast.Name)
        and func.value.id in os_modules
    ) or (isinstance(func, ast.Name) and func.id in os_walks)
    if walks:
        handlers = [call.args[2]] if len(call.args) >= 3 else []
        handlers += [kw.value for kw in call.keywords if kw.arg == "onerror"]
        return not handlers or any(isinstance(h, ast.Constant) and h.value is None for h in handlers)
    if isinstance(func, ast.Attribute) and func.attr in _LISTING_NAMES:
        return not (isinstance(func.value, ast.Name) and func.value.id in _NOT_LISTINGS)
    return False


def _sites(node: ast.AST, scope: str, names: tuple[set[str], set[str]]) -> Iterator[tuple[int, str, str]]:
    for child in ast.iter_child_nodes(node):
        inner = scope
        inner_names = names
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inner = child.name if scope == "<module>" else f"{scope}.{child.name}"
            inner_names = _os_names(child, names)
        if isinstance(child, ast.Call) and _is_site(child, *names):
            text = ast.unparse(child).splitlines()[0]
            yield child.lineno, scope, text if len(text) <= 100 else text[:97] + "..."
        yield from _sites(child, inner, inner_names)


def findings(path: Path) -> Iterator[tuple[int, str, str]]:
    """``(line, scope, call text)`` for each site in one file; the scope is the dotted ``class`` and ``def`` names around it."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    yield from _sites(tree, "<module>", _os_names(tree))


def _files(paths: Sequence[Path]) -> Iterator[tuple[Path, str]]:
    """Each ``*.py`` under the given files and directories with its path relative to ``ROOT`` when it is under it."""
    for top in paths:
        for path in sorted(top.rglob("*.py")) if top.is_dir() else [top]:
            try:
                yield path, path.resolve().relative_to(ROOT).as_posix()
            except ValueError:
                yield path, path.as_posix()


def read_baseline(path: Path) -> tuple[list[tuple[int, str, str, str]], list[str]]:
    """The rows ``(line, path, function, reason)`` of the baseline and the problems found in them."""
    rows: list[tuple[int, str, str, str]] = []
    problems: list[str] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [field.strip() for field in line.split("|", 2)]
        where = f"{path.name}:{number}"
        if len(fields) != 3 or not fields[0] or not fields[1]:
            problems.append(f"{where}: row `{line}` is not `path | function | reason`")
            continue
        reason = fields[2]
        label = next((name for name in LABELS if reason.startswith(name)), None)
        if label is None:
            problems.append(f"{where}: the reason of `{fields[0]} | {fields[1]}` starts with none of: {', '.join(LABELS)}")
        elif not reason[len(label) :].strip():
            problems.append(f"{where}: the reason of `{fields[0]} | {fields[1]}` says nothing after {label}")
        rows.append((number, fields[0], fields[1], reason))
    return rows, problems


def check(paths: Sequence[Path], baseline: Path, *, full: bool) -> list[str]:
    """The failures, one line each: a new site, a row whose site is gone, a bad row, the pinned count."""
    rows, failures = read_baseline(baseline)
    found: dict[tuple[str, str], list[tuple[int, str]]] = {}
    scanned: set[str] = set()
    for path, shown in _files(paths):
        scanned.add(shown)
        for line, function, text in sorted(findings(path)):
            found.setdefault((shown, function), []).append((line, text))
    wanted = Counter((path, function) for _, path, function, _ in rows)
    for (shown, function), sites in sorted(found.items()):
        rows_here = wanted[(shown, function)]
        if len(sites) <= rows_here:
            continue
        # The baseline has no line numbers, so with fewer rows than sites the new one cannot be told: name them all.
        ratio = f" ({rows_here} row(s) for {len(sites)} sites)" if rows_here else ""
        for line, text in sites:
            failures.append(f"{shown}:{line}: {function}: {text}{ratio}")
    for (shown, function), count in sorted(wanted.items()):
        if (full or shown in scanned) and count > len(found.get((shown, function), [])):
            surplus = count - len(found.get((shown, function), []))
            failures.append(
                f"{baseline.name}: delete {surplus} row(s) `{shown} | {function}`: the site is gone, and the list only shrinks"
            )
    if full and len(rows) != BASELINE_ROWS:
        failures.append(
            f"{baseline.name} has {len(rows)} rows and BASELINE_ROWS is {BASELINE_ROWS}: lower the constant "
            "when a row is deleted, raise it only with a new row a reviewer has read"
        )
    return failures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("paths", nargs="*", type=Path, help="files or directories (default: the package)")
    parser.add_argument("--baseline", type=Path, default=BASELINE, help="the baseline file")
    args = parser.parse_args(argv)
    failures = check(args.paths or [PACKAGE], args.baseline, full=not args.paths)
    for failure in failures:
        print(failure)
    if failures:
        print(f"{len(failures)} listing failure(s). {_ADVICE} See #1620.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
