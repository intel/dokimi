# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claim of a backticked dotted name ``pkg.sub.name`` whose first segment is a package of the tree (#1922) or a declared dependency (#1923), contract §8."""

from __future__ import annotations

import itertools
import posixpath
import re
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import braces
from .dependencies import PYPROJECT, declared, normalize
from .identifier_claims import call_head, identifier_verdict
from .own_files import corpus_words, is_own_file, lexical

if TYPE_CHECKING:
    from .core import Scan

MODULE_SUFFIXES = (".py", ".pyi", ".pyx")
DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")  # core.DOC_SUFFIXES, which core.py cannot lend: it imports this module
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


def alternatives(claim: str) -> list[str]:
    """The names a ``{a, b}`` brace in ``claim`` spells (blanks after a comma allowed); empty when it has no brace."""
    return braces.expand(_BLANK_AFTER_COMMA.sub(",", claim)) or []  # mutation-ok[drop-clause]: both callers read `None` and `[]` alike


def check(scan: Scan, file: str, line: int, span: str, ctx: str) -> bool:
    """Claim ``span`` when it is a dotted name of Python names that starts with a package or module of the tree, or with a declared dependency; ``False`` when it is not.

    A trailing argument list is dropped first. A ``{a, b}`` brace (blanks after a comma allowed) spells alternatives, each
    judged by :func:`verdict`; the span is one claim, ``ok`` when every alternative is, and no claim when one is no claim.
    """
    claim = call_head(span)
    alts = alternatives(claim)
    got = braces.judge(alts, lambda a: verdict(scan, file, a), scan.explanation) if alts else verdict(scan, file, claim)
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
        if scan.exists(first) or segs[-1] in FILE_EXTENSIONS:
            return None
        known = scan.cached("declared", lambda: declared(scan.text(PYPROJECT)))
        dep = known.get(normalize(first))
        if not dep:
            return _typo(scan, first, known)
        why = f"`{first}` is not a package or module of this tree"
        scan.cached("dependencied", dict)[why] = dep
        return "unresolved", why
    got = _resolved(scan, base, segs)
    if base and got[0] != "ok":  # a relative name may mean another package of that name, such as an alias; the base itself is not ok
        other = next((head for d, head in _heads(scan, first) if _resolved(scan, d, segs)[0] == "ok"), None)
        if other:
            return "unresolved", f"{got[1]}; `{first}` may be {other}, which has it"
    return got


def _heads(scan: Scan, first: str) -> list[tuple[str, str]]:
    """Each directory of the tree that holds ``first`` as a package (``<d>/<first>/__init__.py``) or a module, with that package's directory or the module's file; one pass over the files per scan."""
    def index() -> dict[str, dict[str, str]]:
        found: dict[str, dict[str, str]] = {}
        for f in scan.files:
            pkg = posixpath.dirname(f) if f.endswith("/__init__.py") else ""
            stem = next((f[:-len(e)] for e in MODULE_SUFFIXES if f.endswith(e)), "")
            if pkg or stem:
                where = pkg or stem
                found.setdefault(posixpath.basename(where), {}).setdefault(posixpath.dirname(where), f"{pkg}/" if pkg else f)
        return found
    return sorted(scan.cached("heads", index).get(first, {}).items())


def _resolved(scan: Scan, base: str, segs: list[str]) -> tuple[str, str]:
    """``(status, why)`` of ``segs`` read at ``base``: the module part walked from it, and the module's own attribute looked up in its files."""
    n, where, pkg = _walk(scan, base, segs)
    if n == len(segs):
        return "ok", f"`{where}` is in the tree"
    if pkg is not None and n < len(segs) - 1 and segs[n] not in scan.words():
        return "fail", f"{pkg}/{segs[n]}.py or {pkg}/{segs[n]}/__init__.py not in the tree"
    status, why = identifier_verdict(scan, segs[-1], segs[-1])
    scoped = status == "ok" and (pkg is None or n == len(segs) - 1)
    tracked, scope = _scope(scan, where, pkg) if scoped else (False, [])
    if not tracked:  # a module or package whose tracked files hold no code lacks the name; one reached through a link lists none
        return status, f"{why}; the module part is {where}" if base else why
    return _scoped(scan, segs[n], scope, f"the package {pkg}/" if pkg else where, "" if segs[n] == segs[-1] else f"; {why}")


def _one_edit(a: str, b: str) -> bool:
    """Whether ``b`` is ``a`` with one character inserted, deleted or replaced, or two neighbours swapped."""
    if len(a) == len(b):
        diff = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]  # mutation-ok[flip-bool]: the lengths are equal here, so `strict` never raises
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = sorted((a, b), key=len)
    if len(long) - len(short) != 1:
        return False  # mutation-ok[return-none]: the one caller reads it as false either way
    i = next((k for k, (x, y) in enumerate(zip(short, long, strict=False)) if x != y), len(short))
    return short[i:] == long[i + 1:]


def _typo(scan: Scan, first: str, known: dict[str, dict[str, str]]) -> tuple[str, str] | None:
    """``fail`` for a first segment one edit from a package or module at the root or from a declared dependency (#2094); ``None`` for one of 2 characters or fewer (``np``), of the standard library or that is a word of the tree, and for any other."""
    if len(first) <= 2 or first in sys.stdlib_module_names:
        return None
    heads = scan.cached("root_heads", lambda: sorted({posixpath.dirname(f) for f in scan.files if f.count("/") == 1 and f.endswith("/__init__.py")}
                                                     | {f[:-3] for f in scan.files if "/" not in f and f.endswith(".py")}))
    near = next((f"`{h}`" for h in heads if _one_edit(first, h)), None) or next(
        (f"the declared dependency {d['name']}" for k, d in known.items() if _one_edit(normalize(first), k)), None)
    if near is None or first in scan.words():
        return None
    return "fail", f"`{first}` is no package or module of this tree and not found in tracked non-doc files; did you mean {near}?"


def _scope(scan: Scan, where: str, pkg: str | None) -> tuple[bool, list[str]]:
    """``(tracked, files)``: the files that define the attributes of the module ``where`` (its ``.py``, ``.pyi``, ``.pyx`` and ``.pxd``), or of the package ``pkg`` (its ``__init__.py`` first, then each file under it), that :func:`_code` reads (#2084); ``tracked`` is whether the tree lists any file there, read or not.

    Only files the tree lists under these paths count, so a package reached through a link to a directory is not tracked.
    """
    if pkg is None:
        stem = where.rpartition(".")[0]
        listed = [f for f in (stem + e for e in (*MODULE_SUFFIXES, ".pxd")) if f in scan.file_set]
    else:
        init = [f"{pkg}/__init__.py"] if f"{pkg}/__init__.py" in scan.file_set else []
        listed = init + [f for f in scan.files if f.startswith(f"{pkg}/") and f not in init]
    return bool(listed), [f for f in listed if _code(scan, f)]


def _code(scan: Scan, path: str) -> bool:
    """Whether ``path`` is a file whose words the identifier check reads: no doc, no guidance file, no file of dokimi's own (the manifest, ``.dokimi/``)."""
    name = posixpath.basename(path)
    own = scan.cached("own_files", lambda: frozenset(lexical(p) for p in scan.manifest_paths))
    return path not in scan.guidance and not is_own_file(path, own) and (name == "CMakeLists.txt" or name.startswith("requirements") or not name.lower().endswith(DOC_SUFFIXES))


def _file_words(scan: Scan, path: str) -> set[str]:
    """The words of one file, split as :meth:`Scan.words` splits them; read once per scan."""
    cache: dict[str, set[str]] = scan.cached("file_words", dict)
    if path not in cache:
        cache[path] = corpus_words([scan.text(path)])
    return cache[path]


def _scoped(scan: Scan, attr: str, scope: list[str], label: str, rest: str) -> tuple[str, str]:
    """``ok`` naming the files of ``scope`` that have the word ``attr``; else ``fail`` naming up to three other files that have it."""
    held = [f for f in scope if attr in _file_words(scan, f)]
    if held:
        return "ok", f"`{attr}` in {', '.join(held[:3])}{rest}"
    outside = list(itertools.islice((f for f in scan.files if _code(scan, f) and attr in _file_words(scan, f)), 3))
    return "fail", f"`{attr}` not found in tracked non-doc files of {label}; it is in {', '.join(outside) or 'files outside it'}"
