# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Model-independent byte accounting for Claude Code memory."""

from pathlib import Path
from typing import TypedDict

from dokimi.files import InputError
from dokimi.memory.lint import INDEX_MAX_BYTES, INDEX_MAX_LINES
from dokimi.memory.snapshots import snapshot_entries
from dokimi.memory.store import INDEX_NAME
from dokimi.memory.usage import report_paths


class Observation(TypedDict):
    logs: int
    sessions: int
    read_errors: int
    startup_bytes: int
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


def _observed(directory: str, files: dict[str, int], startup: int, logs: list[str], source: str | None) -> Observation:
    usage = report_paths(Path(directory), files.keys(), logs, source)
    demand = {path: (usage["notes"][path]["reads"] + usage["notes"][path]["injections"]) * files[path]
              for path in usage["observed_paths"]}
    return {
        "logs": usage["logs"],
        "sessions": usage["sessions"],
        "read_errors": usage["read_errors"],
        "startup_bytes": startup * usage["sessions"],
        "on_demand_full_file_bytes": sum(demand.values()),
        "on_demand_by_path": demand,
    }


def report(directory: str, logs: list[str], source: str | None) -> Budget:
    root = Path(directory)
    entries = snapshot_entries(directory)
    index = root / INDEX_NAME
    index_info = entries.get(index)
    startup = index_bytes = 0
    if index_info is not None:
        index_bytes = index_info.st_size
        try:
            with index.open("rb") as stream:
                startup = _startup_bytes(stream.read(INDEX_MAX_BYTES))
        except OSError as exc:
            raise InputError(f"cannot read snapshot {root}: {exc}") from exc
    files = {path.relative_to(root).as_posix(): info.st_size for path, info in entries.items()}
    return {
        "index_present": index_info is not None,
        "index_bytes": index_bytes,
        "startup_bytes_per_session": startup,
        "index_bytes_beyond_limit": index_bytes - startup,
        "files": files,
        "observed": _observed(directory, files, startup, logs, source) if logs else None,
    }
