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
import re
from collections import deque
from pathlib import Path, PurePosixPath
from typing import Any

from .budget import _CODE_BLOCK, IMPORT, _normalize, _strip_code_spans
from .harness_profile import HarnessProfile
from .login_carry import LOGIN_FILES
from .reach_reps import _covers, _dir, checks_surprises
from .source import RepoTree

# any @path, not only a Markdown one: the harness imports @package.json or @~/.aws/credentials too
_ANY_IMPORT = re.compile(r"(?<!\S)@(\S+)")
AUTO = ("loaded", "truncated")  # the classes of a file the harness loaded by itself, a tool read aside


class ImportGraph:
    """The ``@`` imports among the probed files, by route: a path a probed file can be read at (the file or a link to
    it) -> the probed routes its text imports from there. Empty for a profile that follows no import."""

    def __init__(self, tree: RepoTree, groups: dict[str, list[str]], profile: HarnessProfile) -> None:
        self.target_of = {alias: target for target, aliases in groups.items() for alias in (target, *aliases)}
        self.routes_of = {target: (target, *aliases) for target, aliases in groups.items()}
        self.names = profile.guidance_names
        self.max_depth = profile.import_max_depth
        self.edges: dict[str, list[str]] = {}
        self.escapes: list[tuple[str, str]] = []  # (route, @path) naming a file outside the tree: the host's
        if not profile.follows_imports:
            return
        for target, routes in self.routes_of.items():
            try:
                text = tree.read_text(target)  # a link reads as its target
            except (OSError, ValueError, RuntimeError):  # RuntimeError: a link loop before Python 3.13
                continue
            prose = _strip_code_spans(_CODE_BLOCK.sub("", text))
            found = IMPORT.findall(prose)
            for route in routes:
                here = route.rsplit("/", 1)[0] + "/" if "/" in route else ""
                self.escapes += [(route, raw) for raw in _ANY_IMPORT.findall(prose)
                                 if raw.startswith(("/", "~")) or not _normalize(here + raw)]
                paths = (_normalize(here + raw) for raw in found if not raw.startswith("/"))
                hits = [p for p in dict.fromkeys(paths) if p in self.target_of and self.target_of[p] != target]
                if hits:
                    self.edges[route] = hits

    def walk(self, classes: dict[str, str], cwd: str, read: str | None) -> tuple[set[str], set[str]]:
        """For one rep of one scenario: the ``not_loaded`` files held for the approval (see the module), and the files
        the harness reached as imports there (--confirm-surprises' exemption). A tool read (``fetched``) is no
        evidence the harness followed a file's imports, so the walk goes only through loaded or truncated files."""
        if not self.edges:
            return set(), set()
        auto = {f for f, c in classes.items() if c in AUTO}
        read_dir = _dir(read) if read else None
        starts = [r for f in sorted(auto) for r in self.routes_of.get(f, (f,))
                  if PurePosixPath(r).name in self.names and (_covers(_dir(r), cwd) or
                                                             (read_dir is not None and _covers(_dir(r), read_dir)))]
        held: set[str] = set()
        imported: set[str] = set()
        depth: dict[tuple[str, bool, bool], int] = {}
        self._walk(deque((r, 0, False, True) for r in starts), classes, cwd, held, imported, depth)
        # a loaded file no walk reached loaded some other way: its imports start at its own path, but are no evidence
        # for the --confirm-surprises exemption, which needs a live route from a start
        reached = {key[0] for key in depth if not key[1]}
        rest = [f for f in sorted(auto) if not any(r in reached for r in self.routes_of.get(f, (f,)))]
        self._walk(deque((f, 0, False, False) for f in rest), classes, cwd, held, imported, depth)
        return held, imported

    def _walk(self, queue: deque, classes: dict[str, str], cwd: str, held: set[str], imported: set[str],
              depth: dict[tuple[str, bool, bool], int]) -> None:
        """Breadth first over (route, gated, live): ``gated`` once the route has crossed the approval gate (an import
        from outside the cwd that did not load), so only what lies behind a gate is held, by the route that crossed
        it; ``live`` while every file from a start loaded, so only those imports exempt a load from a surprise."""
        while queue:
            route, d, gated, live = queue.popleft()
            if depth.get((route, gated, live), d + 1) <= d:
                continue
            depth[(route, gated, live)] = d
            if self.max_depth is not None and d >= self.max_depth:
                continue  # the harness reads this file but follows none of its imports
            for path in self.edges.get(route, ()):
                target = self.target_of[path]
                cls = classes.get(target)
                if cls in AUTO:
                    if live:  # behind a held or unreached file: the harness did not reach it through this import
                        imported.add(target)
                    queue.append((path, d + 1, False, live))
                elif cls == "not_loaded" and (gated or _outside(path, cwd)):
                    held.add(target)
                    queue.append((path, d + 1, True, False))

    def imported(self, plan: list[Any], per_reps: list[list[list[dict[str, Any]]]],
                 seeded: list[Any]) -> dict[str, set[str]]:
        """Scenario id -> the files some rep loaded through an import active in that same rep (--confirm-surprises'
        exemption): a vote can join reps that saw the import with reps that did not."""
        out: dict[str, set[str]] = {}
        for scenario, cells_of_reps in zip(plan, per_reps, strict=True):
            got: set[str] = set()
            for cells in cells_of_reps:
                classes = {f.path: c["class"] for f, c in zip(seeded, cells, strict=True)}
                got |= {f for f in self.walk(classes, scenario.cwd, scenario.read)[1] if classes[f] == "loaded"}
            out[scenario.id] = got
        return out

    def check_contained(self, approve: bool) -> None:
        """Refuse to pre-approve external imports when a probed file imports a path outside the tree: approved, the
        harness would read that host file (an absolute, ``~`` or escaping path) into the model's context."""
        if approve and self.escapes:
            route, raw = self.escapes[0]
            raise ApprovalError(f"--approve-external-imports: {route} imports @{raw}, a path outside the repository; "
                                "approved, the harness would read that host file into the model's context")

    def mark_held(self, cells: list[dict[str, Any]], seeded: list[Any], scenario: Any) -> list[dict[str, Any]]:
        """One rep's ``classify`` results (in ``seeded`` order) with each held file relabelled ``held``."""
        classes = {s.path: c["class"] for s, c in zip(seeded, cells, strict=True)}
        held, _ = self.walk(classes, scenario.cwd, scenario.read)
        return [{**c, "class": "held"} if s.path in held else c for s, c in zip(seeded, cells, strict=True)]


def _outside(path: str, cwd: str) -> bool:
    return bool(cwd) and cwd not in (str(p) for p in PurePosixPath(path).parents)


class OptionError(ValueError):
    """A ``repo reach`` option the profile or the other options make meaningless (check_options)."""


class ApprovalError(OptionError):
    """--approve-external-imports for a profile that declares no approval to write, or one it cannot write."""


def check_options(profile: HarnessProfile, reps: int, approve: bool, confirm: bool) -> None:
    """The checks of --reps, --approve-external-imports and --confirm-surprises, made by the CLI and by run_reach
    before the workspace is built: at least one rep, an approval the profile can write, a profile whose rules
    --confirm-surprises can judge (contract §7)."""
    if reps < 1:
        raise OptionError(f"--reps must be at least 1, not {reps}")
    check_approval(profile, approve)
    if confirm and not checks_surprises(profile.guidance):
        raise OptionError(f"--confirm-surprises judges cells against an ancestors-of-cwd resolution; "
                          f"{profile.name} declares {profile.guidance.get('resolution')!r}")


def clear_old_traces(trace_dir: Path) -> None:
    """Remove the earlier run's trace files: traces/ is the record of this run only. A directory that cannot be listed
    is an OptionError naming it (run_reach turns it into a ReachError)."""
    try:
        old_traces = list(trace_dir.iterdir())
    except OSError as exc:
        raise OptionError(f"cannot list {trace_dir}: {exc.strerror or exc}") from exc
    for old in old_traces:
        if re.match(r"^\d{2,}-.*\.(stdout|events\.jsonl)$", old.name) and old.is_file():
            old.unlink()


def check_approval(profile: HarnessProfile, approve: bool) -> None:
    """Refuse ``--approve-external-imports`` for a profile without ``external_import_approval`` (it would change
    nothing and still read as approved), or whose approval file is the login file --carry-login copies (the approval
    would be written back into the operator's own login)."""
    if not approve:
        return
    gate = profile.external_import_approval
    if not gate:
        raise ApprovalError(f"--approve-external-imports needs external_import_approval in the harness profile; "
                            f"{profile.name} declares none")
    login = LOGIN_FILES.get(profile.config_dir_env or "") if profile.carry_login else None
    if login and gate["file"].casefold() == login[0].casefold():  # one file on a case-insensitive disk
        raise ApprovalError(f"--approve-external-imports with --carry-login: {profile.name}'s approval file "
                            f"{gate['file']} is the carried login file")


def write_approval(profile: HarnessProfile, config_dir: Path, workspace: Path, cwd: str) -> None:
    """Pre-approve external imports in a scenario's config directory: the profile's per-project flags, set for the
    workspace (the git root, which the harness keys its project on) and for the scenario's working directory."""
    gate = profile.external_import_approval
    if not gate:
        return
    flags = {flag: True for flag in gate["flags"]}
    target = config_dir / gate["file"]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ApprovalError(f"{profile.path}: cannot make the folder of the approval file {gate['file']}: {exc}") from None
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
