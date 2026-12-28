# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claim of a backticked dotted name ``pkg.sub.name`` whose first segment is a package of the tree (#1922) or a declared dependency (#1923), contract §8."""

from __future__ import annotations

import ast
import itertools
import posixpath
import re
import sys
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from . import braces
from .dependencies import PYPROJECT, declared, normalize
from .extension_rules import extension_rules
from .identifier_claims import call_head, identifier_verdict
from .own_files import CorpusWords, corpus_words, is_own_file, is_scan_report, lexical

if TYPE_CHECKING:
    from .core import Scan

MODULE_SUFFIXES = (".py", ".pyi", ".pyx")
DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")  # core.DOC_SUFFIXES, which core.py cannot lend: it imports this module
FILE_EXTENSIONS = frozenset({"cfg", "conf", "env", "ini", "json", "lock", "log", "md", "py", "rst", "service", "sh", "toml", "txt", "xml", "yaml", "yml"})  # `gunicorn.conf` is a file of the repository, not a name in the package
_BRACE_BLANKS = re.compile(r"[ \t]*([{,}])[ \t]*")  # Markdown writes `{a, b}`, `{ a, b }` and `{a ,b}` as often as `{a,b}`; a blank outside a brace makes no Python name either way
_STAR_IMPORT = re.compile(r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+\*", re.MULTILINE)
_MODULE_GETATTR = re.compile(r"^(?:async[ \t]+)?def[ \t]+__getattr__\b", re.MULTILINE)  # a file `ast` cannot read (Cython): the definition at the left margin

def head_base(is_file: Callable[[str], bool], file: str, first: str) -> str | None:
    """Where the first segment of a dotted name in ``file`` is read: ``""`` at the root (``<first>/__init__.py`` or ``<first>.py``), else ``None`` or the nearest directory of ``file`` or above it that is inside a package (``<base>/__init__.py``) and holds ``first`` as a subpackage or a module (#2088)."""
    if is_file(f"{first}/__init__.py") or is_file(f"{first}.py"):
        return ""
    return next((b for b in _package_dirs(is_file, file) if is_file(f"{b}/{first}/__init__.py") or any(is_file(f"{b}/{first}{e}") for e in MODULE_SUFFIXES)), None)


def _package_dirs(is_file: Callable[[str], bool], file: str) -> Iterator[str]:
    """The directory of ``file`` and each one above it, nearest first, that is inside a package (``<dir>/__init__.py``); the root is none."""
    base = posixpath.dirname(file)
    while base:
        if is_file(f"{base}/__init__.py"):
            yield base
        base = posixpath.dirname(base)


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
    """The names a ``{a, b}`` brace in ``claim`` spells (blanks around a comma or inside the braces allowed); empty when it has no brace."""
    return braces.expand(_BRACE_BLANKS.sub(r"\1", claim)) or []  # mutation-ok[drop-clause]: both callers read `None` and `[]` alike


def check(scan: Scan, file: str, line: int, span: str, ctx: str) -> bool:
    """Claim ``span`` when it is a dotted name of Python names that starts with a package or module of the tree, or with a declared dependency; ``False`` when it is not.

    A trailing argument list is dropped first. A ``{a, b}`` brace (blanks around a comma or inside the braces allowed) spells alternatives, each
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
    is no module of its package, no word of the package's files and no module a build rule declares is a module part the tree
    lacks (``fail``, :func:`_module_part`); the last segment is checked as an identifier.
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
        known = _declared(scan)
        dep = known.get(normalize(first))
        if not dep:
            return _typo(scan, file, first, segs[1:], known)
        why = f"`{first}` is not a package or module of this tree"
        scan.cached("dependencied", dict)[why] = dep
        return "unresolved", why
    got = _resolved(scan, base, segs)
    if base and got[0] != "ok":  # a relative name may mean another package of that name, such as an alias, or the standard library or a dependency the sibling shadows; the base itself is not ok
        dep = _declared(scan).get(normalize(first))
        foreign = "the standard library module" if first in sys.stdlib_module_names else f"the declared dependency {dep['name']}" if dep else None
        if foreign:
            return "unresolved", f"{got[1]}; `{first}` may be {foreign}"
        other = next((head for d, head in _heads(scan, first) if _resolved(scan, d, segs)[0] == "ok"), None)
        if other:
            return "unresolved", f"{got[1]}; `{first}` may be {other}, which has it"
    return got


def _declared(scan: Scan) -> dict[str, dict[str, str]]:
    """The dependencies ``pyproject.toml`` declares, by normalized name; read once per scan."""
    return scan.cached("declared", lambda: declared(scan.text(PYPROJECT)))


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
    part = _module_part(scan, segs[:n + 1], where, pkg) if pkg is not None and n < len(segs) - 1 else None
    if part and part[0] == "fail":
        return part
    status, why = identifier_verdict(scan, segs[-1], segs[-1])
    if part and status.startswith("ok"):
        return part
    scoped = status == "ok" and (pkg is None or n == len(segs) - 1)
    tracked, scope = _scope(scan, where, pkg) if scoped else (False, [])
    if not tracked:  # a module or package whose tracked files hold no code lacks the name; one reached through a link lists none
        return status, f"{why}; the module part is {where}" if base else why
    return _scoped(scan, segs[n], scope, f"the package {pkg}/" if pkg else where, "" if segs[n] == segs[-1] else f"; {why}")


def _module_part(scan: Scan, name: list[str], where: str, pkg: str) -> tuple[str, str] | None:
    """``None`` when the last segment of ``name``, no module of the package ``pkg`` and followed by another segment, may be an attribute of it or a module the tree only builds; else its ``(status, why)`` (#2132).

    It is one when the code of the package's files has the word (of any file of the tree when :func:`_scope` leaves the package open or lists none of its files), when a build rule
    declares it (:mod:`.extension_rules`), and when a ``.gitignore`` or build rule settles its file as generated. It is ``unresolved`` when a build
    rule's name cannot be read and a build file has the word, else ``fail``. A word only comments have counts nowhere (#2142).
    """
    seg = name[-1]
    tracked, files = _scope(scan, where, pkg)
    words = scan.corpus()
    spelled = seg in words.every and seg not in words.in_comment
    if spelled and (not tracked or any(_in_code(scan, f, seg) for f in files)):
        return None
    why = f"{pkg}/{seg}.py or {pkg}/{seg}/__init__.py not in the tree"
    rules = extension_rules(scan)
    if rules.declare(f"{pkg}/{seg}".replace("/", "."), ".".join(name)) or scan._missing([f"{pkg}/{seg}.py", f"{pkg}/{seg}/__init__.py"], False, why)[0] != "fail":
        return None
    built = next((f for f in rules.unread if _in_code(scan, f, seg)), None)
    if built:
        return "unresolved", f"{why}; `{seg}` is in {built}, and a build file of this tree declares an extension module under a name this scan cannot read"
    outside = list(itertools.islice((f for f in (scan.files if spelled else ()) if _code(scan, f) and _in_code(scan, f, seg)), 3))
    if outside:
        return "fail", f"{why}; `{seg}` is in {', '.join(outside)}"
    place = words.in_comment.get(seg)
    return "fail", f"{why}; `{seg}` is only in a comment, {place[0]}:{place[1]}" if place else why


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


def _typo(scan: Scan, file: str, first: str, rest: list[str], known: dict[str, dict[str, str]]) -> tuple[str, str] | None:
    """``fail`` for a first segment one edit from a package or module at the root, from one in a package directory ``file`` is in (:func:`_package_dirs`, #2134) or from a declared dependency (#2094), when ``rest`` bears the near name out; ``None`` for one of 2 characters or fewer (``np``), of the standard library or that is a word of the tree, and for any other.

    A later segment bears a package or module out when it is a module of the package or a word of its files, and a dependency
    when a non-doc file spells ``<dependency>.<segment>``; otherwise the span is prose (``api.example`` next to ``app.py``).
    """
    if len(first) <= 2 or first in sys.stdlib_module_names or first in scan.corpus().every:
        return None
    near = next((f"`{h}` in {base}/" if base else f"`{h}`" for base in ("", *_package_dirs(scan.is_file, file)) for h in _names_in(scan, base)
                 if _one_edit(first, h) and _bears_out(scan, posixpath.join(base, h), rest)), None) or next(
        (f"the declared dependency {d['name']}" for k, d in known.items() if _one_edit(normalize(first), k) and _spelled(scan, f"{k}.{rest[0]}")), None)
    if near is None:
        return None
    return "fail", f"`{first}` is no package or module of this tree and not found in tracked non-doc files; did you mean {near}?"


def _names_in(scan: Scan, base: str) -> list[str]:
    """The packages and modules directly in the directory ``base`` that :func:`head_base` reads there: a module at the root is a ``.py``; read once per scan."""
    def index() -> list[str]:
        inside = [f.removeprefix(f"{base}/") for f in scan.files if not base or f.startswith(f"{base}/")]
        return sorted({posixpath.dirname(f) for f in inside if f.count("/") == 1 and f.endswith("/__init__.py")}  # mutation-ok[drop-clause]: a directory with no `__init__.py` has no file for `_bears_out` to read, so it would claim nothing
                      | {f[:-len(e)] for f in inside if "/" not in f for e in (MODULE_SUFFIXES if base else (".py",)) if f.endswith(e)})
    return scan.cached(f"names_in:{base}", index)


def _bears_out(scan: Scan, head: str, rest: list[str]) -> bool:
    """Whether a segment of ``rest`` is a module of the package ``head`` (its path from the root) or a word of the files of ``head`` (a package or a module)."""
    pkg = head if scan.is_file(f"{head}/__init__.py") else None
    if pkg is not None and any(scan.is_file(f"{pkg}/{rest[0]}{e}") for e in (*MODULE_SUFFIXES, "/__init__.py")):  # mutation-ok[drop-clause]: a module has no members, `None/<seg>.py` names no file
        return True
    words = set().union(*(_file_words(scan, f) for f in _scope(scan, f"{head}.py", pkg)[1]))
    return any(s in words for s in rest)


def _spelled(scan: Scan, name: str) -> bool:
    """Whether a non-doc file of the tree holds ``name``."""
    return any(_code(scan, f) and name in (text := scan.text(f)) and not is_scan_report(text) for f in scan.files)


def _scope(scan: Scan, where: str, pkg: str | None) -> tuple[bool, list[str]]:
    """``(tracked, files)``: the files that define the attributes of the module ``where`` (its ``.py``, ``.pyi``, ``.pyx`` and ``.pxd``), or of the package ``pkg`` (its ``__init__.py`` first, then each file under it), that :func:`_code` reads (#2084); ``tracked`` is whether the tree lists any file there, read or not, and none read leaves the scope open.

    Only files the tree lists under these paths count, so a package reached through a link to a directory is not tracked. A module
    ``__getattr__``, or an ``import *`` from a module that is no file of the package (any ``import *`` in a module's files), leaves
    the scope open: its attributes may live in a file outside it, such as a compiled extension, so the caller checks the whole tree.
    """
    if pkg is None:
        stem = where.rpartition(".")[0]
        listed = [f for f in (stem + e for e in (*MODULE_SUFFIXES, ".pxd")) if f in scan.file_set]
    else:
        init = [f"{pkg}/__init__.py"] if f"{pkg}/__init__.py" in scan.file_set else []
        listed = init + [f for f in scan.files if f.startswith(f"{pkg}/") and f not in init]
    read = [f for f in listed if _code(scan, f)]
    return bool(listed) and not _open(scan, pkg, read), read


def _open(scan: Scan, pkg: str | None, files: list[str]) -> bool:
    """Whether a file of ``files`` has a module ``__getattr__`` or an ``import *`` from a module that is not a file of the package ``pkg`` (none is, for a module)."""
    for f in files:
        getattr_, stars = _module_hooks(scan, f)
        if getattr_ or any(not _held(scan, pkg, f, dots, mod) for dots, mod in stars):
            return True
    return False


def _module_hooks(scan: Scan, path: str) -> tuple[bool, list[tuple[str, str]]]:
    """``(getattr_, stars)`` of the module ``path``: whether it defines ``__getattr__`` in its own scope (at the top level or under an ``if`` or ``try``), not in a class or a function (a method hook gives no attribute of the module), and the ``(dots, module)`` of each ``from <dots><module> import *`` statement; read once per scan."""
    cache: dict[str, tuple[bool, list[tuple[str, str]]]] = scan.cached("module_hooks", dict)
    if path not in cache:
        cache[path] = _read_hooks(scan.text(path))
    return cache[path]


def _read_hooks(text: str) -> tuple[bool, list[tuple[str, str]]]:
    """Read the hooks of a module's text: from its syntax tree, and from its lines when ``ast`` cannot read it (Cython); a docstring or comment that shows an import is no statement."""
    text = text.removeprefix("\ufeff")
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _MODULE_GETATTR.search(text) is not None, _STAR_IMPORT.findall(text)
    getattr_, stars = False, []
    todo: list[ast.AST] = list(tree.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "__getattr__":
            getattr_ = True
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            stars.append(("." * node.level, node.module or ""))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            todo.extend(c for c in ast.iter_child_nodes(node) if isinstance(c, (ast.stmt, ast.excepthandler, ast.match_case)))
    return getattr_, stars


def _held(scan: Scan, pkg: str | None, file: str, dots: str, mod: str) -> bool:
    """Whether ``from <dots><mod> import *`` in ``file`` reads a module file under the package ``pkg``."""
    if pkg is None:
        return False
    base = posixpath.dirname(file)
    for _ in dots[1:]:
        base = posixpath.dirname(base)
    target = posixpath.join(base, *mod.split(".")) if dots and mod else base if dots else mod.replace(".", "/")
    return (target == pkg or target.startswith(f"{pkg}/")) and (scan.is_file(f"{target}/__init__.py") or any(scan.is_file(f"{target}{e}") for e in MODULE_SUFFIXES))


def _code(scan: Scan, path: str) -> bool:
    """Whether ``path`` is a file whose words the identifier check reads: no doc, no guidance file, no file of dokimi's own (the manifest, ``.dokimi/``)."""
    name = posixpath.basename(path)
    own = scan.cached("own_files", lambda: frozenset(lexical(p) for p in scan.manifest_paths))
    return path not in scan.guidance and not is_own_file(path, own) and (name == "CMakeLists.txt" or name.startswith("requirements") or not name.lower().endswith(DOC_SUFFIXES))


def _file_corpus(scan: Scan, path: str) -> CorpusWords:
    """The words of one file, split as :meth:`Scan.corpus` splits them; read once per scan."""
    cache: dict[str, CorpusWords] = scan.cached("file_words", dict)
    if path not in cache:
        cache[path] = corpus_words([(path, scan.text(path))])
    return cache[path]


def _file_words(scan: Scan, path: str) -> set[str]:
    """The words of one file, those of its comments included."""
    return _file_corpus(scan, path).every


def _in_code(scan: Scan, path: str, word: str) -> bool:
    """Whether the file ``path`` has ``word`` outside its comments."""
    words = _file_corpus(scan, path)
    return word in words.every and word not in words.in_comment


def _scoped(scan: Scan, attr: str, scope: list[str], label: str, rest: str) -> tuple[str, str]:
    """``ok`` naming the files of ``scope`` that have the word ``attr``; else ``fail`` naming up to three other files that have it."""
    held = [f for f in scope if attr in _file_words(scan, f)]
    if held:
        return "ok", f"`{attr}` in {', '.join(held[:3])}{rest}"
    outside = list(itertools.islice((f for f in scan.files if _code(scan, f) and attr in _file_words(scan, f)), 3))
    return "fail", f"`{attr}` not found in tracked non-doc files of {label}; it is in {', '.join(outside) or 'files outside it'}"
