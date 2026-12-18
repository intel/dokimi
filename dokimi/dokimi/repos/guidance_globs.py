# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Selecting a path with a manifest's guidance globs (docs/repo-evaluation-contract.md §2).

``guidance.instructions: all`` adds the instruction globs of :mod:`.instruction_rules`; a glob has no negation, so
the ones whose rule leaves a name out (``CLAUDE.local.md`` below a skills directory) travel with that name list.
Every reader of ``manifest.guidance_globs`` tests a path through :func:`matches_guidance`.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

from dokimi.pattern_glob import match_posix_glob


class GuidanceGlobs(tuple[str, ...]):
    """The globs of a manifest's guidance, a plain tuple to a reader that only iterates them.

    ``excluded`` maps a glob the manifest did not write (an instruction glob ``instructions: all`` added) to the
    base names it matches but its rule does not. A plain tuple of globs, as a test passes, excludes nothing.
    """

    excluded: dict[str, frozenset[str]]

    def __new__(cls, globs: Iterable[str] = (), excluded: dict[str, frozenset[str]] | None = None) -> GuidanceGlobs:
        self = super().__new__(cls, globs)
        self.excluded = excluded or {}
        return self

    def exclusion_key(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """``excluded`` as a hashable value: two globs tuples that compare equal can still select differently."""
        return tuple((g, tuple(sorted(n))) for g, n in sorted(self.excluded.items()))

    @classmethod
    def from_key(cls, globs: Iterable[str], key: tuple[tuple[str, tuple[str, ...]], ...]) -> GuidanceGlobs:
        return cls(globs, {g: frozenset(n) for g, n in key})


def glob_selects(globs: Iterable[str], glob: str, path: str) -> bool:
    """Whether ``glob``, one of a manifest's ``globs``, selects ``path``: it matches and the name is not one it excludes."""
    left_out = getattr(globs, "excluded", {}).get(glob, ())
    return match_posix_glob(glob, path) and PurePosixPath(path).name not in left_out


def matches_guidance(globs: Iterable[str], path: str) -> bool:
    """Whether a manifest's guidance ``globs`` (``manifest.guidance_globs``) select ``path``; the one test every reader uses."""
    return any(glob_selects(globs, g, path) for g in globs)
