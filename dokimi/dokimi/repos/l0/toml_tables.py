# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``toml_table`` claim of a code span such as ``[tool.toy-ci]``: the TOML file its line names defines that table (#2089), contract §8."""

from __future__ import annotations

import posixpath
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..source_errors import SourceError
from .dependencies import PYPROJECT
from .dependency_cues import doubted, names_toml_by_backslash
from .resolved_before import was_resolved

if TYPE_CHECKING:
    from .claim import Claim
    from .core import Scan
    from .markdown import Pieces

_KEY = r"""(?:[A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|'[^']*')"""
_TABLE = re.compile(rf"\[\[?[ \t]*{_KEY}(?:[ \t]*\.[ \t]*{_KEY})*[ \t]*\]\]?")  # tomllib then refuses unequal brackets
# a string or a comment of a file that parsed: what is left has only the brackets of headers, arrays and inline tables
_OPAQUE = re.compile("|".join((r'"""(?:\\.|[^\\])*?"""+', r"'''.*?'''+", r'"(?:\\.|[^"\\\n])*"', r"'[^'\n]*'", r"#[^\n]*")), re.DOTALL)
_UNNAMED = frozenset({"project", "build-system", "tool"})  # the first keys read in a ``pyproject.toml`` the line does not name
_STANDARD = _UNNAMED | {"dependency-groups"}  # the top-level tables the packaging specifications allow


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Toml; frozen only guards it against edits
class Toml:
    """A parsed file, or the ``problem`` that left it without data."""

    data: dict[str, Any] = field(default_factory=dict)
    problem: str = ""


def read(scan: Scan, path: str) -> Toml:
    """The TOML file at ``path`` of the tree, also below a link to a directory; parsed once per scan."""
    return scan.cached(f"toml:{path}", lambda: _parse(scan, path))


def _text(scan: Scan, path: str) -> tuple[str, str | None]:
    real = path if path in scan.file_set else scan.tree.resolve(path)
    return scan.text(real), scan.unread_reason(real)


def _parse(scan: Scan, path: str) -> Toml:
    try:
        text, unread = _text(scan, path)
    except SourceError as exc:  # below a link to a directory: a link that is dangling, loops or leaves the tree
        unread = str(exc)
    if unread:
        return Toml(problem=f"{path} was not read ({unread})")
    try:
        return Toml(tomllib.loads(text))
    except tomllib.TOMLDecodeError:
        return Toml(problem=f"{path} is not valid TOML")
    except (ValueError, RecursionError):  # the scanned tree is untrusted: neither may stop the scan
        return Toml(problem=f"{path} cannot be parsed: it is nested too deep or holds an integer past the digit limit")


def _keys(header: str) -> tuple[str, ...] | None:
    """The keys of a table header, unquoted as TOML does; ``None`` for one TOML refuses."""
    try:
        node: Any = tomllib.loads(header)
    except (ValueError, RecursionError):
        return None
    keys = []
    while node:
        [(key, node)] = node.items()
        keys.append(key)
        node = node[0] if isinstance(node, list) else node
    return tuple(keys)


def _is_value(span: str) -> bool:
    """Whether ``span`` is a TOML array too (``["linux"]``, ``[1]``, ``[[1]]``): on a line about a setting it is the value."""
    try:
        tomllib.loads(f"x = {span}")
    except tomllib.TOMLDecodeError:
        return False
    except (ValueError, RecursionError):
        return True  # an integer past the digit limit
    return True


def _headers(text: str) -> dict[tuple[str, ...], int]:
    """The line of the first header of each table; a line inside a multi-line string or array is none."""
    shown = _OPAQUE.sub(lambda m: "''" + "\n" * m[0].count("\n"), text)
    out: dict[tuple[str, ...], int] = {}
    depth = 0
    # mutation-ok[flip-bool]: the substitution keeps every line end, so the two splits have one length
    for n, (line, code) in enumerate(zip(text.split("\n"), shown.split("\n"), strict=True), 1):
        if depth == 0 and code.lstrip().startswith("[") and (m := _TABLE.match(line.strip())) and (keys := _keys(m[0])):
            out.setdefault(keys, n)
        depth += sum(code.count(c) for c in "[{") - sum(code.count(c) for c in "]}")
    return out


def _tables(value: Any) -> list[dict[str, Any]]:
    """``value`` as tables: itself, or each element of an array of tables; none for a plain value."""
    if isinstance(value, dict):
        return [value]
    return list(value) if isinstance(value, list) and all(isinstance(v, dict) for v in value) else []


def _defines(data: dict[str, Any], keys: tuple[str, ...]) -> bool:
    """Whether ``data`` has a table at ``keys``, by whatever syntax; one inside an array of tables counts."""
    nodes = [data]
    for key in keys:
        nodes = [t for node in nodes for t in _tables(node.get(key))]
    return bool(nodes)


def _place(scan: Scan, path: str, keys: tuple[str, ...]) -> str:
    """``pyproject.toml:5``, the line of the header; the file alone for a dotted key, an inline table or an implied parent."""
    line = scan.cached(f"toml_headers:{path}", lambda: _headers(_text(scan, path)[0])).get(keys)
    return f"{path}:{line}" if line else path


def _judge(scan: Scan, span: str, keys: tuple[str, ...], files: list[str], doubt: str, before: bool) -> tuple[str, str] | None:
    """The verdict on ``files``, less a ``pyproject.toml`` that cannot have the table (``[test]`` beside it is an extra),
    unless the baseline resolved the span (``before``), so a removed table is not taken for one.

    ``doubt`` says why a file that lacks the table may not be the one meant: ``unresolved`` then, not ``fail``."""
    files = [f for f in files if before or posixpath.basename(f) != PYPROJECT or keys[0] in _STANDARD or keys[0] in read(scan, f).data]
    if not files:
        return None
    for f in files:
        if _defines(read(scan, f).data, keys):
            return "ok", _place(scan, f, keys)
    if problems := [p for f in files if (p := read(scan, f).problem)]:
        return "unresolved", "; ".join(problems)
    why = f"{', '.join(files)} {'has' if len(files) == 1 else 'have'} no table {span}"
    return ("unresolved", f"{why}; {doubt}") if doubt else ("fail", why)


def _verdict(scan: Scan, span: str, keys: tuple[str, ...], named: list[Claim], bases: list[str], before: bool) -> tuple[str, str] | None:
    """Judge a table on the files the ``path`` claims ``named`` of its line resolved to, else on the nearest ``pyproject.toml``."""
    if named:
        files = list(dict.fromkeys(c.match for c in named if c.match and scan.is_file(c.match)))
        exact = all(c.status == "ok" and c.match in files for c in named)
        return _judge(scan, span, keys, files, "" if exact else "a TOML file the line names was only guessed or not found", before)
    near = next((p for b in bases if scan.is_file(p := posixpath.join(b, PYPROJECT))), None)
    if keys[0] not in _UNNAMED:
        return None
    if near is None:
        return ("unresolved", f"no {PYPROJECT} from the guidance file's directory up") if before else None
    return _judge(scan, span, keys, [near], "the line names no TOML file, so it may mean another", before)


def check(scan: Scan, file: str, pieces: Pieces, bases: list[str], claims: list[Claim]) -> None:
    """Add the ``toml_table`` claims of ``file``; ``claims`` are those its spans gave, ``bases`` the directories from it up.

    A claim has no ``match``: a line updated with a renamed file keeps the text of its table claim, which ``--baseline`` would fail."""
    named: dict[int, list[Claim]] = {}
    for c in claims:
        if c.kind == "path" and (c.match or c.claim.rstrip(".,:;")).endswith(".toml"):
            named.setdefault(c.line, []).append(c)
    places: Counter[tuple[int, str]] = Counter()
    for n, span, ctx in pieces.spans:
        place = places[n, span]
        places[n, span] += 1
        if not _TABLE.fullmatch(span) or _is_value(span):
            continue
        if n not in named and names_toml_by_backslash(ctx):  # not the nearest `pyproject.toml`
            continue
        before = was_resolved(scan, file, "toml_table", span)
        if (keys := _keys(span)) and (got := _verdict(scan, span, keys, named.get(n, []), bases, before)):
            scan.add(file, n, "toml_table", span, *doubted(scan, file, n, span, place, got), ctx)
