# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Checks that need every task base, not only the eval tree (contract §2, §3).

A task's ``base`` is usually older than the revision the manifest was read
from. Guidance that was deleted upstream after a base still exists at that
base, and the ``guidance:none`` arm must remove it there, so the globs are
evaluated per base. A base that no longer resolves would fail every run of its
task, so it is an error here.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from dokimi import process

from .guidance_globs import alternative_warnings, glob_selects, matches_guidance
from .manifest import RepoCheckReport, RepoManifest, unreadable_guidance
from .overlays import overlay_of
from .source import GitTree, RepoTree, SourceError, isolated_git_env

MCP_CONFIG = ".mcp.json"


NOT_UTF8 = "not valid UTF-8 text"


def mcp_config_error(text: str) -> str | None:
    """Why ``text`` is not a ``.mcp.json`` the agent's CLI starts with (a JSON object whose ``mcpServers``, when
    there is one, is an object), or ``None``. The CLI exits before its first turn on anything else, which a
    run would grade as a task failure."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        return f"not valid JSON ({exc})"
    except RecursionError:
        return "not valid JSON (nested too deeply)"
    if not isinstance(data, dict):
        return f"not a JSON object (got {type(data).__name__})"
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        return f"`mcpServers` is not an object (got {type(data['mcpServers']).__name__})"
    return None


def tree_mcp_error(tree: RepoTree) -> str | None:
    """``mcp_config_error`` of the ``.mcp.json`` at the root of ``tree``; ``None`` without one."""
    try:
        if not tree.is_file(MCP_CONFIG):
            return None
        return mcp_config_error(tree.read_text(MCP_CONFIG))
    except UnicodeDecodeError:  # the runner refuses the same bytes in the workspace
        return NOT_UTF8
    except (SourceError, OSError):
        return None


class ConfigRefused(ValueError):
    """A configuration the agent's CLI rejects, found before any cell runs: a usage error (exit 2), not a crash."""


def check_mcp_configs(git_dir: Any, tasks: list[Any], profile: Any, tools: str,
                      base_dirs: Mapping[str, Any] = {}) -> None:
    """Before a run: refuse a task base whose ``.mcp.json`` the profile would pass to the agent (the ``all`` tool
    mode) and the agent's CLI would not accept, instead of every cell of the task failing as a task failure.
    A task in ``base_dirs`` (a suite's) is read in the git dir it maps to; one mapped to None is not read."""
    if not profile.applied_args(tools, frozenset({MCP_CONFIG})):
        return
    for where, base in dict.fromkeys((base_dirs.get(t.id, git_dir) if base_dirs else git_dir, t.base) for t in tasks):
        if where is None:
            continue
        problem = tree_mcp_error(GitTree(where, base))
        if problem:
            raise ConfigRefused(f"{MCP_CONFIG} at task base {base} is {problem}; `--tools all` passes it to the agent, "
                             "which exits on it before its first turn. Fix or remove the file, or use --tools read/none")


def _patch_paths(fields: list[str]) -> set[str]:
    """Every path ``git apply --numstat -z`` names (``fields``, its output split on NUL): ``added<TAB>deleted<TAB>path``,
    one per file, a renamed one by its new name only."""
    return {rest[2] for rest in (f.split("\t", 2) for f in fields) if len(rest) == 3}


def setup_writes_guidance(tree: RepoTree, manifest: RepoManifest, patches: tuple[str, ...]) -> bool:
    """Whether one of the setup patches at ``patches`` in ``tree`` names a file the guidance globs match or an
    overlay, as ``git apply`` reads it (its bytes, unchanged); a patch that cannot be read or is no patch counts as
    one."""
    with tempfile.TemporaryDirectory() as tmp:  # in no work tree: git there names only the paths under its cwd
        env = process.Env.only((), {**isolated_git_env(), "GIT_CEILING_DIRECTORIES": str(Path(tmp).parent)})
        for path in patches:
            try:
                done = process.git("apply", "--numstat", "-z", "-", cwd=tmp, input=tree.read_bytes(path), env=env)
            except (SourceError, OSError):
                return True
            if not done.ok or any(overlay_of(p) is not None or matches_guidance(manifest.guidance_globs, p)
                                  for p in _patch_paths(done.nul_fields())):
                return True
    return False


def _unreadable_at_base(base_tree: RepoTree, found: list[str], base: str) -> list[str]:
    """A warning for each guidance match at a base that is no file to read (#1304); bases are checked once,
    so it names the base, not the tasks sharing it."""
    whys = {m: unreadable_guidance(base_tree, m) for m in found}
    return [f"guidance file not scanned at base {base!r}: {m}: {why}" for m, why in whys.items() if why]


def _glob_warnings(manifest: RepoManifest, nowhere: list[str], seen: set[str], where: str) -> list[str]:
    """A warning for each glob of ``nowhere``, which matches at no tree, then for each alternative of another written glob
    that matches none of ``seen``, the files of every tree."""
    return [f"guidance glob matches no file{where}: {p}" for p in nowhere] + [
        w for p in manifest.written_globs if p not in nowhere for w in alternative_warnings(p, seen, where=where)]


def check_bases(report: RepoCheckReport, open_base: Callable[[str], RepoTree],
                unmatched_at_eval_tree: list[str], tree: RepoTree) -> None:
    """Resolve each distinct task base and record what the guidance globs match there; ``tree`` holds the tasks."""
    manifest = report.manifest
    by_base: dict[str, list[str]] = {}
    failed: set[str] = set()
    matched_somewhere: set[str] = set()
    overlaid: set[str] = set()
    seen = set(tree.files())  # the eval tree's files and each base's, for the alternatives of a glob
    for task in report.tasks:
        if task.base in by_base or task.base in failed:
            continue
        try:
            base_tree = open_base(task.base)
            files = base_tree.files()
        except SourceError as exc:
            report.errors.append(f"task {task.id}: base {task.base!r} does not resolve in {report.tree}: {exc}")
            failed.add(task.base)
            continue
        seen.update(f for f in files if not manifest.in_eval_dir(f))
        found: list[str] = []
        for pattern in manifest.guidance_globs:
            matched = [f for f in files
                       if glob_selects(manifest.guidance_globs, pattern, f) and not manifest.in_eval_dir(f)]
            if matched:
                matched_somewhere.add(pattern)
            found.extend(m for m in matched if m not in found)
        by_base[task.base] = found
        report.warnings.extend(_unreadable_at_base(base_tree, found, task.base))
        if any(overlay_of(f) is not None and not manifest.in_eval_dir(f) for f in files):
            overlaid.add(task.base)  # guidance:none removes it and guidance:overlay keeps it, globs or not
        problem = tree_mcp_error(base_tree)
        if problem:
            report.warnings.append(f"task {task.id}: {MCP_CONFIG} at base {task.base!r} is {problem}; `repo run --tools all` "
                                 "would fail every cell of it as a task failure")

    report.guidance_by_base = {base: len(found) for base, found in by_base.items()}
    where = f"any of the {len(by_base)} task base(s) that resolved" if failed else "any task base"
    nowhere = [p for p in unmatched_at_eval_tree if p not in matched_somewhere]
    report.warnings.extend(_glob_warnings(manifest, nowhere, seen, f" at the eval tree or at {where}"))
    bare = sorted(t.id for t in report.tasks if report.guidance_by_base.get(t.base) == 0 and t.base not in overlaid
                  and not setup_writes_guidance(tree, manifest, t.setup_patches))  # they apply before the arm
    if bare:
        report.notes.append(
            f"no file the guidance globs match and no AGENTS.<agent>.md overlay at the base of {len(bare)} task(s) "
            "or in their setup patches; there guidance:none, raw and bridge give the same "
            "workspace and as-skill, overlay and format= fail preparation, so leave these tasks out of comparisons "
            f"among those arms (guidance:rev:, patch: and +skill: parts bring their own files): {', '.join(bare)}"
        )

