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
directory, or is imported by a held file. Reported tokens always win: only a ``not_loaded`` cell is relabelled. With
the flag the approval is written into each scenario's config directory and every cell is the measured one.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from .budget import _CODE_BLOCK, IMPORT, _normalize, _strip_code_spans
from .harness_profile import HarnessProfile
from .source import RepoTree

_SEEN = ("loaded", "truncated", "fetched")


def import_edges(tree: RepoTree, groups: dict[str, list[str]]) -> dict[str, set[str]]:
    """Probed file -> the probed files its text ``@``-imports (an alias import names its target). Code blocks and code
    spans are skipped, as the harness skips them; an absolute path or one that leaves the tree imports nothing probed."""
    target_of = {alias: target for target, aliases in groups.items() for alias in (target, *aliases)}
    edges: dict[str, set[str]] = {}
    for f in groups:
        try:
            text = tree.read_text(f)
        except (OSError, ValueError, RuntimeError):  # RuntimeError: a link loop before Python 3.13
            continue
        here = f.rsplit("/", 1)[0] + "/" if "/" in f else ""
        for raw in IMPORT.findall(_strip_code_spans(_CODE_BLOCK.sub("", text))):
            path = "" if raw.startswith("/") else _normalize(here + raw)
            if path in target_of and target_of[path] != f:
                edges.setdefault(f, set()).add(target_of[path])
    return edges


def _outside(path: str, cwd: str) -> bool:
    return bool(cwd) and cwd not in (str(p) for p in PurePosixPath(path).parents)


def mark_held(records: list[dict[str, Any]], cwd_of: dict[str, str], edges: dict[str, set[str]]) -> None:
    """Relabel, in place, each ``not_loaded`` record that is an external import held for approval (see the module)."""
    by_scenario: dict[str, dict[str, dict[str, Any]]] = {}
    for r in records:
        by_scenario.setdefault(r["scenario"], {})[r["file"]] = r
    for scenario, cells in by_scenario.items():
        cwd = cwd_of.get(scenario, "")
        changed = True
        while changed:  # a held file's own imports are held too
            changed = False
            for importer, targets in edges.items():
                source = cells.get(importer)
                if source is None or source["class"] not in (*_SEEN, "held"):
                    continue
                for target in targets:
                    cell = cells.get(target)
                    if cell and cell["class"] == "not_loaded" and (source["class"] == "held" or _outside(target, cwd)):
                        cell["class"] = "held"
                        changed = True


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
    projects = {p.as_posix(): dict(flags) for p in dict.fromkeys((workspace, workspace / cwd))}
    target = config_dir / gate["file"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"projects": projects}, indent=2), encoding="utf-8")
