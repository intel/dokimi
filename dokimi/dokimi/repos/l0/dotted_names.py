# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claim of a backticked dotted name ``pkg.sub.name`` whose first segment is a package of the tree (#1922) or a declared dependency (#1923), contract §8."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import braces
from .dependencies import PYPROJECT, declared, normalize
from .identifier_claims import call_head, identifier_verdict

if TYPE_CHECKING:
    from .core import Scan

MODULE_SUFFIXES = (".py", ".pyi", ".pyx")
FILE_EXTENSIONS = frozenset({"cfg", "conf", "env", "ini", "json", "lock", "log", "md", "py", "rst", "service", "sh", "toml", "txt", "xml", "yaml", "yml"})  # `gunicorn.conf` is a file of the repository, not a name in the package
_BLANK_AFTER_COMMA = re.compile(r",[ \t]+")  # Markdown writes `{a, b}` as often as `{a,b}`; a comma outside a brace is no Python name either way

def head_base(is_file: Callable[[str], bool], file: str, first: str) -> str | None:
    """Where the first segment of a dotted name in ``file`` is read: ``""`` at the root (``<first>/__init__.py`` or ``<first>.py``), else ``None`` or the nearest directory of ``file`` or above it that is inside a package (``<base>/__init__.py``) and holds ``first`` as a subpackage or a module (#2088)."""
    if is_file(f"{first}/__init__.py") or is_file(f"{first}.py"):
        return ""
    base = posixpath.dirname(file)
    while base:
        if is_file(f"{base}/__init__.py") and (is_file(f"{base}/{first}/__init__.py") or any(is_file(f"{base}/{first}{e}") for e in MODULE_SUFFIXES)):
            return base
        base = posixpath.dirname(base)
    return None


def _walk(scan: Scan, base: str, segs: list[str]) -> tuple[int, str, str | None]:
    """Where the module part of ``segs`` read at ``base`` ends: the number of segments the tree holds as modules, the file of the last one, and the package directory it is (``None`` for a module).

    The first segment is a package or module at ``base``. Each next one is a subpackage (``<dir>/<seg>/__init__.py``, or a
    tracked directory), or a module (``<dir>/<seg>.py``, ``.pyi`` or ``.pyx``) while the current one is a package; the walk
    stops at the first segment that is neither.
    """
    first = posixpath.join(base, segs[0])
    pkg: str | None = first if scan.is_file(f"{first}/__init__.py") else None
    where = f"{first}/__init__.py" if pkg else next((f"{first}{e}" for e in MODULE_SUFFIXES if scan.is_file(f"{first}{e}")), "")
    n = 1
    while pkg is not None and n < len(segs):  # mutation-ok[drop-clause]: a module has no members, `None/<seg>.py` names no file, so the loop breaks at once
        seg = segs[n]
        module = next((f"{pkg}/{seg}{ext}" for ext in MODULE_SUFFIXES if scan.is_file(f"{pkg}/{seg}{ext}")), "")
        if scan.is_file(f"{pkg}/{seg}/__init__.py"):
            pkg, where = f"{pkg}/{seg}", f"{pkg}/{seg}/__init__.py"
        elif module:
            pkg, where = None, module
        elif f"{pkg}/{seg}" in scan.dir_set:  # a namespace package: a directory with no `__init__.py`
            pkg, where = f"{pkg}/{seg}", f"{pkg}/{seg}"
        else:
            break
        n += 1
    return n, where, pkg


def check(scan: Scan, file: str, line: int, span: str, ctx: str) -> bool:
    """Claim ``span`` when it is a dotted name of Python names that starts with a package or module of the tree, or with a declared dependency; ``False`` when it is not.

    A trailing argument list is dropped first. A ``{a, b}`` brace (blanks after a comma allowed) spells alternatives, each
    judged by :func:`verdict`; the span is one claim, ``ok`` when every alternative is, and no claim when one is no claim.
    """
    claim = call_head(span)
    alts = braces.expand(_BLANK_AFTER_COMMA.sub(",", claim))
    got = braces.judge(alts, lambda a: verdict(scan, file, a)) if alts else verdict(scan, file, claim)
    if got is None:
        return False
    scan.add(file, line, "identifier", claim, *got, ctx)
    return True


def verdict(scan: Scan, file: str, claim: str) -> tuple[str, str] | None:
    """``(status, why)`` of one dotted name in ``file``, or ``None`` when it is no claim.

    The module part is resolved against the tree, from the root or from the base :func:`head_base` finds, and a segment that
    is no module and no word of the tree is a module part it lacks (``fail``); the last segment is checked as an identifier.
    A first segment the tree lacks but ``pyproject.toml`` declares is ``unresolved`` and names the dependency, as a path
    that starts with one does.
    """
    segs = claim.split(".")
    if len(segs) < 2 or not all(s.isidentifier() for s in segs):
        return None
    first = segs[0]
    base = head_base(scan.is_file, file, first)
    if base is None:
        dep = None if scan.exists(first) or segs[-1] in FILE_EXTENSIONS else scan.cached("declared", lambda: declared(scan.text(PYPROJECT))).get(normalize(first))
        if not dep:
            return None
        why = f"`{first}` is not a package or module of this tree"
        scan.cached("dependencied", dict)[why] = dep
        return "unresolved", why
    n, where, pkg = _walk(scan, base, segs)
    if n == len(segs):
        return "ok", f"`{where}` is in the tree"
    if pkg is not None and n < len(segs) - 1 and segs[n] not in scan.words():
        return "fail", f"{pkg}/{segs[n]}.py or {pkg}/{segs[n]}/__init__.py not in the tree"
    status, why = identifier_verdict(scan, segs[-1], segs[-1])
    return status, f"{why}; the module part is {where}" if base else why
