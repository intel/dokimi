# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One claim of a scan, as :class:`~dokimi.repos.l0.core.Scan` records it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MATCHES_CAP = 20  # a glob that matched more files means a set, not the files: the report lists none


class Row(dict[str, Any]):
    """A claim's report entry. Two values are for ``--baseline`` and never written: ``found`` holds every file its glob names anywhere in the
    tree, and ``fragment`` is true for a claim read as a missing changelog fragment (#2225)."""

    found: list[str]
    fragment: bool


@dataclass
class Claim:
    file: str
    line: int
    kind: str
    claim: str
    status: str
    why: str
    ctx: str = ""
    gitignore: str = ""  # the rule that made it unresolved, as `.gitignore:1 (`.asv/`)`; empty when none did
    generated: str = ""  # the build rule that declares it as an output, as `meson.build:3 (`custom_target` `gen`)`
    dependency: dict[str, str] | None = None  # the declared dependency its first part is: name, source, table
    reaches: str = ""  # the path a link checked; read inside the scan, never written to the report
    match: str = ""  # the tree path a path claim resolved to (a bare name: the nearest of its matches); empty when it names none
    matches: list[str] = field(default_factory=list)  # the tree paths a glob matched (a guess: the nearest ones)
    every: list[str] = field(default_factory=list)  # every tree path the glob names, at any depth
    fragment: bool = False  # the tree lacks it and it names a changelog fragment, which a release deletes  # mutation-ok[flip-bool]: Scan.add, the one constructor, passes it

    def to_dict(self, **extra: str) -> Row:
        out = Row({"file": self.file, "line": self.line, "kind": self.kind, "claim": self.claim,
                   "status": self.status, "why": self.why, "ctx": self.ctx[:200]}, **extra)
        out.found = self.every or self.matches
        out.fragment = self.fragment
        if self.match:
            out["match"] = self.match
        if 0 < len(self.matches) <= MATCHES_CAP:
            out["matches"] = self.matches
        if self.gitignore:
            out["gitignore"] = self.gitignore
        if self.generated:
            out["generated"] = self.generated
        if self.dependency:
            out["dependency"] = self.dependency
        return out
