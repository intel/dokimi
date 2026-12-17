# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Model-independent byte accounting for Claude Code memory."""

import os
from pathlib import Path
from typing import TypedDict

from dokimi.files import InputError
from dokimi.memory.lint import INDEX_MAX_BYTES, INDEX_MAX_LINES
from dokimi.memory.snapshots import entry_stat, snapshot_entries
from dokimi.memory.store import INDEX_NAME, MemoryStoreError, reject_repository_without_index
from dokimi.memory.usage import observe_paths


class Observation(TypedDict):
    logs: int
    sessions: int
    read_errors: int
    startup_bytes: int
    accesses_without_snapshot_size: int
    on_demand_full_file_bytes: int
    on_demand_by_path: dict[str, int]


class Budget(TypedDict):
    index_present: bool
    index_bytes: int
    startup_bytes_per_session: int
    index_bytes_beyond_limit: int
    files: dict[str, int]
    observed: Observation | None


def _startup_bytes(prefix: bytes) -> int:
    lines = prefix.split(b"\n", INDEX_MAX_LINES)
    if len(lines) > INDEX_MAX_LINES:
        return len(prefix) - len(lines[-1])
    return len(prefix)


def _observed(root: Path, files: dict[str, int], startup: int, logs: list[str], source: str | None) -> Observation:
    activity = observe_paths(root, files.keys(), logs, source, count_unmeasured=True)
    usage = activity.usage
    demand = {path: (usage["notes"][path]["reads"] + usage["notes"][path]["injections"]) * files[path]
              for path in usage["observed_paths"]}
    return {
        "logs": usage["logs"],
        "sessions": activity.startup_sessions,
        "read_errors": usage["read_errors"],
        "accesses_without_snapshot_size": activity.accesses_without_snapshot_size,
        "startup_bytes": startup * activity.startup_sessions,
        "on_demand_full_file_bytes": sum(demand.values()),
        "on_demand_by_path": demand,
    }


def _index_name(root: Path, entries: dict[str, os.stat_result]) -> str | None:
    if INDEX_NAME in entries:
        return INDEX_NAME
    try:
        actual = entry_stat(root / INDEX_NAME)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InputError(f"cannot read snapshot {root}: {exc}") from exc
    return next((name for name, info in entries.items()
                 if name.casefold() == INDEX_NAME.casefold() and os.path.samestat(info, actual)), None)


def report(directory: str, logs: list[str], source: str | None) -> Budget:
    root = Path(directory)
    entries = snapshot_entries(directory)
    index_name = _index_name(root, entries)
    startup = index_bytes = 0
    if index_name is None:
        try:
            reject_repository_without_index(root)
        except (MemoryStoreError, OSError) as exc:
            raise InputError(str(exc)) from exc
        if not entries:
            raise InputError(f"{root}: no {INDEX_NAME} and no *.md files")
    else:
        index_bytes = entries[index_name].st_size
        try:
            with (root / index_name).open("rb") as stream:
                startup = _startup_bytes(stream.read(INDEX_MAX_BYTES))
        except OSError as exc:
            raise InputError(f"cannot read snapshot {root}: {exc}") from exc
    files = {name: info.st_size for name, info in entries.items()}
    return {
        "index_present": index_name is not None,
        "index_bytes": index_bytes,
        "startup_bytes_per_session": startup,
        "index_bytes_beyond_limit": index_bytes - startup,
        "files": files,
        "observed": _observed(root, files, startup, logs, source) if logs else None,
    }
