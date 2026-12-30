# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Selecting a path with a manifest's guidance globs (docs/repo-evaluation-contract.md §2).

``guidance.instructions: all`` adds the instruction globs of :mod:`.instruction_rules`; a glob has no negation, so
the ones whose rule leaves a name out (``CLAUDE.local.md`` below a skills directory) travel with that name list.
Every reader of ``manifest.guidance_globs`` tests a path through :func:`matches_guidance`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from pathlib import PurePosixPath

from dokimi.brace_alternatives import expand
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


def glob_warnings(written: Iterable[str], files: Collection[str]) -> list[str]:
    """A warning for each glob of ``written`` (``manifest.written_globs``) that matches none of ``files``, else its :func:`alternative_warnings`."""
    out: list[str] = []
    for glob in written:
        if any(match_posix_glob(glob, f) for f in files):
            out += alternative_warnings(glob, files)
        else:
            out.append(f"guidance glob matches no file: {glob}")
    return out


def alternative_warnings(glob: str, files: Collection[str], what: str = "guidance glob", where: str = "") -> list[str]:
    """One warning per alternative a brace of ``glob`` spells that matches none of ``files``, for a ``glob`` that matches one (#1745).

    The glob still selects what any alternative selects (a union): ``{**/AGENTS.md,**/CLAUDE.md}`` in a tree with no
    ``CLAUDE.md`` reads ``AGENTS.md``, and the warning says the other half selects nothing. ``expand`` is the spelling
    ``match_posix_glob`` reads: none for a glob with no comma brace or past the cap of 16 alternatives, which warns for none.
    ``what`` is the manifest entry and ``where`` says which trees ``files`` are of, when more than one.
    """
    return [f"{what} alternative matches no file{where}: {alt} (of {glob}, which matches another file)"
            for alt in expand(glob) or () if not any(match_posix_glob(alt, f) for f in files)]
