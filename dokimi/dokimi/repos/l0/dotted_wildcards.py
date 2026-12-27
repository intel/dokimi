# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claim of a dotted name whose last segment holds a ``*`` wildcard (``pkg.bench.time_*``), contract §8 (#2137)."""

from __future__ import annotations

import posixpath
import sys
from typing import TYPE_CHECKING

from .dependencies import PYPROJECT, declared, normalize
from .dotted_names import MODULE_SUFFIXES, _file_words, _resolved, _scope, _walk, head_base, verdict as plain_verdict
from .identifier_claims import _is_wildcard_name, call_head, first_wildcard_match, wildcard_verdict

if TYPE_CHECKING:
    from .core import Scan


def check(scan: Scan, file: str, line: int, span: str, ctx: str) -> bool:
    """Claim ``span`` when every segment but the last is a Python name, the last is a wildcard name and the first is one a plain dotted name is claimed for; ``False`` when it is not.

    ``pkg.*`` holds no name to match, and a pattern that matches a module of its package (``tests.test_*``) is a glob of files: neither is a claim."""
    claim = call_head(span)
    *parts, last = claim.split(".")
    if not parts or not all(p.isidentifier() for p in parts) or not _is_wildcard_name(last):
        return False
    base = head_base(scan.is_file, file, parts[0])
    if base is None:  # a declared dependency or a typo of a known name: the first segment decides, whatever the last is
        got = plain_verdict(scan, file, claim.replace("*", "a"))
    else:
        got = None if _names_modules(scan, base, parts, last) else _judged(scan, base, parts, last)
        if got and base and got[0] != "ok":
            got = _relative(scan, base, parts, last, got)
    if got is None:
        return False
    scan.add(file, line, "identifier", claim, *got, ctx)
    return True


def _names_modules(scan: Scan, base: str, parts: list[str], last: str) -> bool:
    """Whether ``last`` matches a module or subpackage of the package ``parts`` names at ``base``."""
    n, _, pkg = _walk(scan, base, parts)
    if n < len(parts) or pkg is None:
        return False
    inside = [f[len(pkg) + 1:] for f in scan.files if f.startswith(f"{pkg}/")]
    stems = [head for head, below, _ in (f.partition("/") for f in inside) if below]
    stems += [f[:-len(e)] for f in inside for e in MODULE_SUFFIXES if "/" not in f and f.endswith(e)]
    return first_wildcard_match(last, stems) is not None


def _judged(scan: Scan, base: str, parts: list[str], last: str) -> tuple[str, str]:
    """``(status, why)`` of the pattern ``last`` in the module part ``parts`` read at ``base``, by the rules of a plain dotted name (:mod:`.dotted_names`)."""
    n, where, pkg = _walk(scan, base, parts)
    attribute = parts[n] if n < len(parts) else ""  # the module's own attribute: `Widget` of `pkg.core.Widget.time_*`
    if attribute and pkg is not None:  # the plain rule for a segment that is no module; given twice, it is also a last segment the tree has
        plain = _resolved(scan, base, [*parts[:n + 1], attribute])
        if not plain[0].startswith("ok"):
            return plain
    whole = wildcard_verdict(scan, last)
    if whole[0] != "ok" or attribute and pkg is not None:
        return whole
    tracked, scope = _scope(scan, where, pkg)
    if not tracked:  # an open scope, or a package reached through a link
        return whole
    label = f"the package {pkg}/" if pkg else where
    if attribute:
        held = any(attribute in _file_words(scan, f) for f in scope)
        return whole if held else ("fail", f"`{attribute}` not found in tracked non-doc files of {label}")
    found = first_wildcard_match(last, set().union(*(_file_words(scan, f) for f in scope)))
    if found:
        return "ok", f"`{last}` matches `{found}` in {next(f for f in scope if found in _file_words(scan, f))}"
    return "fail", f"`{last}` not found in tracked non-doc files of {label} (no word matches it); outside it, {whole[1]}"


def _relative(scan: Scan, base: str, parts: list[str], last: str, got: tuple[str, str]) -> tuple[str, str]:
    """``got``, or ``unresolved`` when the first segment, read in a package above the guidance file, may be another module: one of
    the standard library, a declared dependency, or a module elsewhere in the tree that has a match."""
    first = parts[0]
    if first in sys.stdlib_module_names:
        return "unresolved", f"{got[1]}; `{first}` may be the standard library module"
    if dep := scan.cached("declared", lambda: declared(scan.text(PYPROJECT))).get(normalize(first)):
        return "unresolved", f"{got[1]}; `{first}` may be the declared dependency {dep['name']}"
    heads = [d for d in scan.by_name.get(first, []) if scan.is_file(f"{d}/__init__.py")]
    heads += [f for e in MODULE_SUFFIXES for f in scan.by_name.get(first + e, [])]
    other = next((h for h in heads if posixpath.dirname(h) != base and _judged(scan, posixpath.dirname(h), parts, last)[0] == "ok"), None)
    return ("unresolved", f"{got[1]}; `{first}` may be {other}, which has it") if other else got
