# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``dependency`` claim of a code span such as ``cmake`` or ``cython>=3.1.0``: the root ``pyproject.toml`` requires it so (#2089), contract §8."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any

from .dependencies import PYPROJECT, group_requirements, normalize, own_name, requirements, split_name
from .dependency_cues import applied, doubted, files_named, is_head, lines_of, listed
from .resolved_before import was_resolved
from .toml_tables import read

if TYPE_CHECKING:
    from .claim import Claim
    from .core import Scan
    from .markdown import Pieces

_CLAUSE = r"(?:=== ?[^ ,;()]+|(?:==|~=|!=|<=|>=|<|>) ?[vV]?\d[A-Za-z0-9._*+!-]*)"
_CLAUSES = rf"{_CLAUSE}(?: ?, ?{_CLAUSE})*"
_REST = re.compile(rf"(?:\[[A-Za-z0-9._, -]*\] ?)?(?:({_CLAUSES})|\( ?({_CLAUSES}) ?\))?")  # after the name: extras and a version


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Declaration; frozen only guards it against edits
class Declaration:
    """One requirement of the file: its name as written, its table and its version clauses, ``None`` for a URL or one that is not read."""

    name: str
    table: str
    clauses: tuple[str, ...] | None

    def shown(self) -> str:
        version = "" if self.clauses else " with no version"
        return f"{self.name}{','.join(self.clauses or ())}{version} ({self.table})"

    def recorded(self) -> dict[str, str]:
        return {"name": self.name, "source": PYPROJECT, "table": self.table}


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Facts; frozen only guards it against edits
class Facts:
    """What the root ``pyproject.toml`` declares, by normalized name, and the ``problem`` of one that declares nothing it could show."""

    known: dict[str, list[Declaration]] = field(default_factory=dict)
    own: str = ""
    dynamic: bool = False  # a build backend computes some of it, so a name the file lacks may still be declared
    missing: bool = False
    problem: str = ""


Verdict = tuple[str, str, dict[str, str] | None]


def _clauses(rest: str) -> tuple[str, ...] | None:
    """The version clauses after a name, blanks dropped (none: an empty tuple); ``None`` when ``rest`` is anything else."""
    m = _REST.fullmatch(" ".join(rest.split()))  # one blank for each run of them, so no run is matched twice
    if m is None:
        return None
    return tuple(c.replace(" ", "") for c in re.findall(_CLAUSE, m[1] or m[2] or ""))


def _facts(scan: Scan) -> Facts:
    if PYPROJECT not in scan.file_set:
        return Facts(missing=True, problem=f"the tree has no {PYPROJECT}")
    toml = read(scan, PYPROJECT)
    known: dict[str, list[Declaration]] = {}
    for table, requirement in [*requirements(toml.data), *group_requirements(toml.data)]:
        if parts := split_name(requirement):
            known.setdefault(normalize(parts[0]), []).append(Declaration(parts[0], table, _clauses(parts[1].partition(";")[0])))
    project: Any = toml.data.get("project")
    dynamic = project.get("dynamic") if isinstance(project, dict) else None
    computed = isinstance(dynamic, list) and any(k in dynamic for k in ("dependencies", "optional-dependencies"))
    return Facts(known, own_name(toml.data), computed, problem=toml.problem)


def _declared(found: list[Declaration], clauses: tuple[str, ...]) -> Verdict:
    """The verdict of a name the file declares; versions are compared as text, clause by clause in any order."""
    if not clauses:
        return "ok", f"{PYPROJECT} declares {found[0].name} ({found[0].table})", found[0].recorded()
    versioned = [d for d in found if d.clauses is not None]
    if not versioned:
        return "unresolved", f"{PYPROJECT} declares {found[0].name} with no version to compare ({found[0].table})", None
    if same := next((d for d in versioned if set(d.clauses or ()) == set(clauses)), None):
        return "ok", f"{PYPROJECT} requires {same.shown()}", same.recorded()
    return "fail", f"{PYPROJECT} requires {', '.join(d.shown() for d in versioned)}", versioned[0].recorded()


def _verdict(facts: Facts, name: str, clauses: tuple[str, ...], before: bool) -> Verdict | None:
    """The verdict of one requirement the text calls a dependency, or ``None`` when it is no claim; ``before``: the baseline held it."""
    key = normalize(name)
    if key in ("python", facts.own):
        return None
    if found := facts.known.get(key):
        return _declared(found, clauses)
    if facts.dynamic or not (before or clauses and not facts.missing):
        return None
    return "unresolved", facts.problem or f"{PYPROJECT} declares no {name}", None


def _speaks(scan: Scan, file: str, pieces: Pieces) -> Callable[[int, str, Facts, bool], bool]:
    """Whether the text calls the span on a line a dependency of this project.

    The word is on the line, or on the opening line of the list item it continues or of an item that one is nested in. The
    nearest of those lines that names a file of requirements must name the root ``pyproject.toml``, else it speaks of another.
    For a span the baseline held, a bare name the tree lacks is no such file: a dropped ``ruamel.yaml`` is a project."""
    lines = cache(lambda: lines_of(scan.text(file)))  # read only for a file with a span that may be a requirement
    on, under, head, named = cache(applied), cache(listed), cache(is_head), cache(files_named)  # once per line

    def other(name: str, facts: Facts, before: bool) -> bool:
        if normalize(name) in facts.known:  # `ruamel.yaml` is a project
            return False
        return not before or "/" in name or name == PYPROJECT or name in scan.by_name

    def speaks(n: int, span: str, facts: Facts, before: bool) -> bool:
        line, item = lines()[n - 1], pieces.item_of.get(n, 0)
        chain = pieces.around.get(item) or (item, *pieces.parents.get(n, ()))  # the continued item's line first, 0 for none
        opener = chain[0]
        above = [lines()[at - 1] for at in chain if at > 0]  # below 0: an item around another, which lends no line
        for text in (line, *above):
            if files := [f for f in named(text) if other(f, facts, before)]:
                if PYPROJECT not in files:
                    return False
                break
        wrapped = [f"{above[0]} {line.strip()}"] if opener else []
        return any(span in on(t) for t in (line, *wrapped)) or span in under(line) and any(head(t) for t in above)

    return speaks


def check(scan: Scan, file: str, pieces: Pieces, claims: list[Claim]) -> None:
    """Add the ``dependency`` claims of ``file``; a span that gave one of ``claims`` (an identifier such as ``mkl_devel``) gives no second."""
    taken = {(c.line, c.claim) for c in claims}
    speaks = _speaks(scan, file, pieces)
    places: Counter[tuple[int, str]] = Counter()
    for n, span, ctx in pieces.spans:
        place = places[n, span]
        places[n, span] += 1
        parts = split_name(span)
        if parts is None or (n, span) in taken or (clauses := _clauses(parts[1])) is None:
            continue
        facts = scan.cached("dependency_facts", lambda: _facts(scan))
        before = was_resolved(scan, file, "dependency", span)
        got = speaks(n, span, facts, before) and _verdict(facts, parts[0], clauses, before)
        if got:
            status, why = doubted(scan, file, n, span, place, got[:2], dependency=True)
            scan.add(file, n, "dependency", span, status, why, ctx)
            scan.claims[-1].dependency = got[2] if status == got[0] else None
