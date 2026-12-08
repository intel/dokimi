# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``held`` class of the reach probe: a guidance file a harness holds back until a one-time approval.

Claude Code imports a file named by ``@path`` in a loaded CLAUDE.md, but a file outside the working directory is an
external import: it loads only once the user has approved external imports for the project (code.claude.com/docs/en/
memory). A real user sees the prompt once and then has the file; the probe's fresh config directory never holds the
approval, so without this class the cell would read ``not_loaded``, as if the file were out of reach.

A profile declares the gate with ``external_import_approval`` (the config file and the per-project flags the harness
reads). In a run without ``--approve-external-imports`` a ``not_loaded`` cell becomes ``held`` when the file is
``@``-imported by a file that loaded in that scenario (or is itself held) and lies outside the scenario's working
directory, or is imported by a held file. This is decided per rep, before the vote (reach_reps). Reported tokens always
win: only a ``not_loaded`` cell is relabelled. With the flag the approval is written into each scenario's config
directory and every cell is the measured one.

Imports are followed as the harness follows them (``repo budget``'s ``_imports``): only for a profile that declares
an import syntax (``guidance.imports``), each ``@path`` relative to the path the importing file was read at (a link
``CLAUDE.md -> docs/shared.md`` holding ``@AGENTS.md`` imports the root AGENTS.md when read as ``CLAUDE.md``), and no
deeper than ``guidance.import_max_depth`` hops from a guidance file the harness loads by itself.
"""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path, PurePosixPath
from typing import Any

from .budget import _CODE_BLOCK, IMPORT, _normalize, _strip_code_spans
from .harness_profile import HarnessProfile
from .reach_overlays import SEEN
from .reach_reps import _covers, _dir
from .source import RepoTree


class ImportGraph:
    """The ``@`` imports among the probed files, by route: a path a probed file can be read at (the file or a link to
    it) -> the probed routes its text imports from there. Empty for a profile that follows no import."""

    def __init__(self, tree: RepoTree, groups: dict[str, list[str]], profile: HarnessProfile) -> None:
        self.target_of = {alias: target for target, aliases in groups.items() for alias in (target, *aliases)}
        self.routes_of = {target: (target, *aliases) for target, aliases in groups.items()}
        self.names = profile.guidance_names
        self.max_depth = profile.import_max_depth
        self.edges: dict[str, list[str]] = {}
        if not profile.follows_imports:
            return
        for target, routes in self.routes_of.items():
            try:
                text = tree.read_text(target)  # a link reads as its target
            except (OSError, ValueError, RuntimeError):  # RuntimeError: a link loop before Python 3.13
                continue
            found = IMPORT.findall(_strip_code_spans(_CODE_BLOCK.sub("", text)))
            for route in routes:
                here = route.rsplit("/", 1)[0] + "/" if "/" in route else ""
                paths = (_normalize(here + raw) for raw in found if not raw.startswith("/"))
                hits = [p for p in dict.fromkeys(paths) if p in self.target_of and self.target_of[p] != target]
                if hits:
                    self.edges[route] = hits

    def file_edges(self) -> dict[str, set[str]]:
        """Probed file -> the probed files it imports through any of its routes (--confirm-surprises' exemption)."""
        out: dict[str, set[str]] = {}
        for route, hits in self.edges.items():
            out.setdefault(self.target_of[route], set()).update(self.target_of[p] for p in hits)
        return out

    def held(self, classes: dict[str, str], cwd: str, read: str | None) -> set[str]:
        """The ``not_loaded`` files of one rep of one scenario that are held for the approval (see the module)."""
        if not self.edges:
            return set()
        seen = {f for f, c in classes.items() if c in SEEN}
        read_dir = _dir(read) if read else None
        starts = [r for f in sorted(seen) for r in self.routes_of.get(f, (f,))
                  if PurePosixPath(r).name in self.names and (_covers(_dir(r), cwd) or
                                                             (read_dir is not None and _covers(_dir(r), read_dir)))]
        held: set[str] = set()
        depth: dict[str, int] = {}
        self._walk(deque((r, 0) for r in starts), classes, cwd, held, depth)
        # a seen file no walk reached loaded some other way: its imports start at its own path
        rest = [f for f in sorted(seen) if not any(r in depth for r in self.routes_of.get(f, (f,)))]
        self._walk(deque((f, 0) for f in rest), classes, cwd, held, depth)
        return held

    def _walk(self, queue: deque, classes: dict[str, str], cwd: str, held: set[str], depth: dict[str, int]) -> None:
        while queue:
            route, d = queue.popleft()
            if depth.get(route, d + 1) <= d:
                continue
            depth[route] = d
            if self.max_depth is not None and d >= self.max_depth:
                continue  # the harness reads this file but follows none of its imports
            importer_held = self.target_of[route] in held
            for path in self.edges.get(route, ()):
                target = self.target_of[path]
                cls = classes.get(target)
                if cls == "not_loaded" and target not in held and (importer_held or _outside(path, cwd)):
                    held.add(target)
                if cls in SEEN or target in held:
                    queue.append((path, d + 1))

    def mark_held(self, cells: list[dict[str, Any]], seeded: list[Any], scenario: Any) -> list[dict[str, Any]]:
        """One rep's ``classify`` results (in ``seeded`` order) with each held file relabelled ``held``."""
        classes = {s.path: c["class"] for s, c in zip(seeded, cells, strict=True)}
        held = self.held(classes, scenario.cwd, scenario.read)
        return [{**c, "class": "held"} if s.path in held else c for s, c in zip(seeded, cells, strict=True)]


def _outside(path: str, cwd: str) -> bool:
    return bool(cwd) and cwd not in (str(p) for p in PurePosixPath(path).parents)


class ApprovalError(ValueError):
    """--approve-external-imports for a profile that declares no approval to write."""


def check_approval(profile: HarnessProfile, approve: bool) -> None:
    """Refuse ``--approve-external-imports`` for a profile without ``external_import_approval``: it would change
    nothing and still read as approved."""
    if approve and not profile.external_import_approval:
        raise ApprovalError(f"--approve-external-imports needs external_import_approval in the harness profile; "
                            f"{profile.name} declares none")


def write_approval(profile: HarnessProfile, config_dir: Path, workspace: Path, cwd: str) -> None:
    """Pre-approve external imports in a scenario's config directory: the profile's per-project flags, set for the
    workspace (the git root, which the harness keys its project on) and for the scenario's working directory."""
    gate = profile.external_import_approval
    if not gate:
        return
    flags = {flag: True for flag in gate["flags"]}
    target = config_dir / gate["file"]
    target.parent.mkdir(parents=True, exist_ok=True)
    config: dict[str, Any] = {}
    if target.is_file():  # a profile config file of the same name: keep its settings, add the approval
        try:
            loaded = json.loads(target.read_text(encoding="utf-8", errors="strict"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ApprovalError(f"{profile.path}: cannot add the external-import approval to {gate['file']}, "
                                f"a config file that is not JSON: {exc}") from None
        if not isinstance(loaded, dict):
            raise ApprovalError(f"{profile.path}: cannot add the external-import approval to {gate['file']}, "
                                "whose JSON is not an object")
        config = loaded
    projects: dict[str, Any] = config["projects"] if isinstance(config.get("projects"), dict) else {}
    for p in dict.fromkeys((workspace, workspace / cwd)):
        old = projects.get(p.as_posix())
        projects[p.as_posix()] = {**(old if isinstance(old, dict) else {}), **flags}
    target.write_text(json.dumps({**config, "projects": projects}, indent=2), encoding="utf-8", errors="strict")
