# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Observed Claude Code memory reads and injections without copying transcript text."""

from __future__ import annotations

import os
from collections.abc import Callable, Collection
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
    accesses_without_snapshot_size: int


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


def _memory_events(session: Session, match: Callable[[str], str | None]) -> dict[str, Usage]:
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
        matching = dict.fromkeys(map(match, event.paths))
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


def memory_roots(snapshot: Path, source: str | None) -> tuple[PurePath, ...]:
    root = _path_spec(source if source is not None else os.path.abspath(snapshot))
    if not root.is_absolute() or ".." in root.parts or "\x00" in str(root):
        raise InputError("--memory-root must be an absolute path without parent traversal")
    return (root,) if source is not None else (root, _path_spec(str(snapshot.resolve())))


def read_memory_logs(logs: list[str]) -> tuple[list[Session], int, int]:
    paths = sorted({Path(log).absolute() for log in logs})
    logs_read = [read_session_tree(path, memory_signals=True) for path in paths]
    omitted = sum(len(session.errors) + session.errors_dropped for session in logs_read)
    sessions, _ = merge_repeats(logs_read)
    return sessions, len(paths), omitted


def report(store: MemoryStore, logs: list[str], source: str | None = None) -> UsageReport:
    paths = [entry.path for entry in store.entries]
    if store.index is not None:
        paths.append(INDEX_NAME)
    return report_paths(store.root, paths, logs, source)


def report_paths(snapshot: Path, relative_paths: Collection[str], logs: list[str], source: str | None) -> UsageReport:
    """Count the same session signals against an explicit inventory of snapshot paths."""
    return observe_paths(snapshot, relative_paths, logs, source).usage


def observe_paths(snapshot: Path, relative_paths: Collection[str], logs: list[str],
                  source: str | None, *, count_unmeasured: bool = False) -> PathObservations:
    """Read memory activity once and count session groups that can load the startup index."""
    roots = memory_roots(snapshot, source)
    names = {base / name: name for base in roots for name in relative_paths}

    def match(value: str) -> str | None:
        path = type(roots[0])(value)
        name = names.get(path)
        if name is not None or not count_unmeasured:
            return name
        if ".." in path.parts or "\x00" in value:
            return None
        for base in roots:
            if path != base and path.is_relative_to(base):
                relative = path.relative_to(base).as_posix()
                return relative.casefold() if isinstance(path, PureWindowsPath) else relative
        return None

    sessions, log_count, omitted = read_memory_logs(logs)
    totals = {name: Usage() for name in sorted(relative_paths)}
    unmeasured = 0
    for session in sessions:
        for name, counts in _memory_events(session, match).items():
            total = totals.get(name)
            if total is None:
                unmeasured += counts.reads + counts.injections
                continue
            total.read_requests += counts.read_requests
            total.reads += counts.reads
            total.injections += counts.injections
            total.sessions += int(counts.observed)
    usage: UsageReport = {
        "logs": log_count,
        "sessions": len(sessions),
        "read_errors": omitted,
        "notes": {name: asdict(counts) for name, counts in totals.items()},
        "observed_paths": [name for name, counts in totals.items() if counts.observed],
    }
    return PathObservations(usage, sum(not session.sidechain_only for session in sessions), unmeasured)
