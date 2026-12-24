# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The project names ``pyproject.toml`` declares as requirements, for a path that starts with one (#1719)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Scan

PYPROJECT = "pyproject.toml"
_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?=\s*(?:$|[\[(<>=!~;@]))")  # PEP 508: the leading name


def normalize(name: str) -> str:
    """``name`` as PEP 503 compares project names: lower case, each run of ``-``, ``_`` and ``.`` as one ``-``."""
    return re.sub(r"[-_.]+", "-", name).lower()


def found_in(known: dict[str, dict[str, str]], target: str, paths: list[str], exists: Callable[[str], bool]) -> dict[str, str] | None:
    """The declared dependency (from :func:`declared`) the first part of the claim ``target`` names, or ``None``.

    ``paths`` are ``target`` at each base it was tried from. None when the tree holds that first part at one of
    them: a directory of its own, so the path is judged as any other.
    """
    if any(exists("/".join(p.split("/")[:len(p.split("/")) - target.count("/")])) for p in paths):
        return None
    return known.get(normalize(target.split("/")[0]))


def noted(scan: Scan, target: str, paths: list[str], why: str, verdict: tuple[str, str]) -> tuple[str, str]:
    """``verdict`` of the path or glob ``target`` the tree lacks, after recording for :meth:`.Scan.add` the declared dependency
    its first part names (:func:`found_in`), when ``verdict`` kept the reason ``why``: no ``.gitignore`` or build rule settled it (#1742).
    A first part with a wildcard is never a declared name, which holds no ``*``, ``?`` or ``[``. The reason of a glob names no base,
    so a claim that finds no dependency drops what an earlier claim of the same reason recorded: its first part is a directory at its bases."""
    seen = scan.cached("dependencied", dict)
    if verdict[1] == why and (dep := found_in(scan.cached("declared", lambda: declared(scan.text(PYPROJECT))), target, paths, scan.exists)):
        seen[why] = dep
    else:
        seen.pop(why, None)
    return verdict


def recorded(seen: dict[str, dict[str, str]], status: str, why: str) -> dict[str, str] | None:
    """The dependency ``seen`` holds for an ``unresolved`` reason ``why`` that starts with a reason it recorded.

    The reason may have gained a ``; ...`` diagnostic after it, or an ``alt: `` of a brace before it.
    """
    if status != "unresolved":
        return None
    for text in (why, why.partition(": ")[2]):
        for end in (len(text), *(m.start() for m in re.finditer("; ", text))):
            if dep := seen.get(text[:end]):
                return dep
    return None


def note_of(dep: dict[str, str], kind: str = "path") -> str:
    what = "a name" if kind == "identifier" else "a path"
    return f"{dep['name']} is a dependency declared in {dep['source']} ({dep['table']}), so this is likely {what} in that package"


def split_name(requirement: str) -> tuple[str, str] | None:
    """The name a requirement starts with, as PEP 508 words it, and the text after it; ``None`` for one that is no name."""
    m = _NAME.match(requirement)
    return None if m is None else (m.group(1), requirement[m.end():])


def _strings(table: str, listed: Any) -> list[tuple[str, str]]:
    """``(table, requirement)`` of each string of a list; a list of the wrong shape adds nothing."""
    return [(table, r) for r in listed if isinstance(r, str)] if isinstance(listed, list) else []


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def requirements(data: dict[str, Any]) -> list[tuple[str, str]]:
    """``(table, requirement)`` from ``[project].dependencies``, each list of ``[project.optional-dependencies]``, then ``[build-system].requires``."""
    project = _table(data, "project")
    found = _strings("[project].dependencies", project.get("dependencies"))
    for extra, listed in _table(project, "optional-dependencies").items():
        found += _strings(f"[project.optional-dependencies].{extra}", listed)
    return found + _strings("[build-system].requires", _table(data, "build-system").get("requires"))


def group_requirements(data: dict[str, Any]) -> list[tuple[str, str]]:
    """``(table, requirement)`` from each list of ``[dependency-groups]`` (PEP 735); an ``include-group`` table adds nothing by itself."""
    return [r for group, listed in _table(data, "dependency-groups").items() for r in _strings(f"[dependency-groups].{group}", listed)]


def own_name(data: dict[str, Any]) -> str:
    """The project's own name, normalized: an extra such as ``all = ["mypkg[cli]"]`` names the project itself."""
    return normalize(str(_table(data, "project").get("name", "")))


def declared(text: str) -> dict[str, dict[str, str]]:
    """Each declared project, by its PEP 503 name, to its ``name`` as written and the first ``table`` that lists it.

    Read from the tables of :func:`requirements`. A file that is not TOML, nested too deep, holding a number past the parser's limit, or a table of the wrong shape, declares nothing.
    The project's own ``[project].name`` is never one of them.
    """
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError):  # the scanned tree is untrusted: neither a deep nesting nor a 5000-digit integer (a plain ValueError; TOMLDecodeError is one too) may stop the scan
        return {}
    out: dict[str, dict[str, str]] = {}
    for table, requirement in requirements(data):
        if parts := split_name(requirement):
            out.setdefault(normalize(parts[0]), {"name": parts[0], "source": PYPROJECT, "table": table})
    out.pop(own_name(data), None)
    return out
