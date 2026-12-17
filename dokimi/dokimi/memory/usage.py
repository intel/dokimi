# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Observed Claude Code memory reads and injections without copying transcript text."""

from __future__ import annotations

import os
from collections.abc import Collection
from dataclasses import asdict, dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import TypedDict

from dokimi.context.session_log import Event, Session, merge_repeats, read_session_tree
from dokimi.files import InputError
from dokimi.memory.store import INDEX_NAME, MemoryStore


class UsageReport(TypedDict):
    logs: int
    sessions: int
    read_errors: int
    notes: dict[str, dict[str, int]]
    observed_paths: list[str]


@dataclass(frozen=True)
class PathObservations:
    usage: UsageReport
    startup_sessions: int


@dataclass
class Usage:
    read_requests: int = 0
    reads: int = 0
    injections: int = 0
    sessions: int = 0

    @property
    def observed(self) -> bool:
        return bool(self.reads or self.injections)


def _path_spec(value: str) -> PurePath:
    windows = PureWindowsPath(value)
    return windows if windows.is_absolute() else PurePosixPath(value)


def _memory_events(session: Session, root: PurePath, names: dict[PurePath, str]) -> dict[str, Usage]:
    notes: dict[str, Usage] = {}
    reads_counted: set[str] = set()
    injections_counted: set[str] = set()
    succeeded = {event.tool_id for event in session.events if event.kind == "tool_success"}
    for event in session.events:
        if not _counts_as_access(event):
            continue
        if event.kind == "memory_injection" and event.uuid:
            if event.uuid in injections_counted:
                continue
            injections_counted.add(event.uuid)
        matching = dict.fromkeys(names.get(type(root)(path)) for path in event.paths)
        for name in matching:
            if name is None:
                continue
            stats = notes.setdefault(name, Usage())
            if event.kind == "memory_injection":
                stats.injections += 1
            elif not event.tool_id or event.tool_id not in reads_counted:
                stats.read_requests += 1
                stats.reads += int(bool(event.tool_id) and event.tool_id in succeeded)
                reads_counted.add(event.tool_id)
    return notes


def _counts_as_access(event: Event) -> bool:
    return event.kind == "memory_injection" or (event.kind == "tool" and event.tool_name == "Read")


def report(store: MemoryStore, logs: list[str], source: str | None = None) -> UsageReport:
    paths = [entry.path for entry in store.entries]
    if store.index is not None:
        paths.append(INDEX_NAME)
    return report_paths(store.root, paths, logs, source)


def report_paths(snapshot: Path, relative_paths: Collection[str], logs: list[str], source: str | None) -> UsageReport:
    """Count the same session signals against an explicit inventory of snapshot paths."""
    return observe_paths(snapshot, relative_paths, logs, source).usage


def observe_paths(snapshot: Path, relative_paths: Collection[str], logs: list[str],
                  source: str | None) -> PathObservations:
    """Read memory activity once and count session groups that can load the startup index."""
    root = _path_spec(source if source is not None else os.path.abspath(snapshot))
    if not root.is_absolute() or ".." in root.parts or "\x00" in str(root):
        raise InputError("--memory-root must be an absolute path without parent traversal")
    roots = (root,) if source is not None else (root, _path_spec(str(snapshot.resolve())))
    names = {base / name: name for base in roots for name in relative_paths}
    paths = sorted({Path(log).absolute() for log in logs})
    logs_read = [read_session_tree(path, memory_signals=True) for path in paths]
    omitted = sum(len(session.errors) + session.errors_dropped for session in logs_read)
    sessions, _ = merge_repeats(logs_read)
    totals = {name: Usage() for name in sorted(relative_paths)}
    for session in sessions:
        for name, counts in _memory_events(session, root, names).items():
            total = totals[name]
            total.read_requests += counts.read_requests
            total.reads += counts.reads
            total.injections += counts.injections
            total.sessions += int(counts.observed)
    usage: UsageReport = {
        "logs": len(paths),
        "sessions": len(sessions),
        "read_errors": omitted,
        "notes": {name: asdict(counts) for name, counts in totals.items()},
        "observed_paths": [name for name, counts in totals.items() if counts.observed],
    }
    return PathObservations(usage, sum(not session.sidechain_only for session in sessions))
