# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One claim of a scan, as :class:`~dokimi.repos.l0.core.Scan` records it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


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

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"file": self.file, "line": self.line, "kind": self.kind, "claim": self.claim,
                               "status": self.status, "why": self.why, "ctx": self.ctx[:200]}
        if self.match:
            out["match"] = self.match
        if self.gitignore:
            out["gitignore"] = self.gitignore
        if self.generated:
            out["generated"] = self.generated
        if self.dependency:
            out["dependency"] = self.dependency
        return out
