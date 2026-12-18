# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Compare frozen Claude Code Markdown snapshots and select context for consolidation (#728)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import defaultdict
from pathlib import Path, PureWindowsPath
from typing import Literal, TypedDict

from dokimi.digest import digest_text
from dokimi.digest_entries import listed_entries
from dokimi.files import InputError, read_json_input

INDEX_NAME = "MEMORY.md"
_REPO_MARKERS = (".git", "pyproject.toml", "setup.py", "CMakeLists.txt", "package.json", "Cargo.toml", "go.mod",
                 "MODULE.bazel", "WORKSPACE", "Makefile")


class Event(TypedDict, total=False):
    note: str
    scope: list[str] | None
    scope_reason: str


class PathChanges(TypedDict):
    added: list[str]
    modified: list[str]
    removed: list[str]
    moved: dict[str, list[str]]


class Retention(TypedDict):
    status: Literal["unchanged", "relocated", "review"]
    paths: list[str]


class Brief(TypedDict):
    mode: Literal["scoped", "full"]
    reason: str
    event: Event | None
    changed_paths: list[str]
    missing_paths_for_review: list[str]
    moved: dict[str, list[str]]
    notes: dict[str, str]
    file_count: int
    payload_bytes: int


def repository_without_index(root: Path) -> str | None:
    """Explain why a directory with a repository marker is invalid when its index is absent."""
    marker = next((name for name in _REPO_MARKERS if (root / name).exists()), None)
    if marker is None:
        return None
    return (f"{root}: has {marker} and no {INDEX_NAME}, so it looks like a repository, "
            "not a memory directory; pass the directory that holds the memory files")


def entry_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise InputError(f"{path}: symbolic links and reparse points are not allowed in a snapshot")
    return info


def _reject_link(path: Path) -> bool:
    entry_stat(path)
    return False


def snapshot_entries(directory: str) -> dict[str, os.stat_result]:
    """Inventory the regular Markdown files in a snapshot without opening them."""
    if not directory:
        raise InputError('snapshot "": no directory given')
    root = Path(directory)
    try:
        if not stat.S_ISDIR(entry_stat(root).st_mode):
            raise InputError(f"{root}: not a directory")
        return {
            path.relative_to(root).as_posix(): info
            for path in sorted(listed_entries(root, drop=_reject_link))
            if path.name.lower().endswith(".md") and (info := _note_stat(path)) is not None
        }
    except OSError as exc:
        raise InputError(f"cannot read snapshot {root}: {exc}") from exc


def _note_stat(path: Path) -> os.stat_result | None:
    info = entry_stat(path)
    if stat.S_ISDIR(info.st_mode):
        return None
    if not stat.S_ISREG(info.st_mode):
        raise InputError(f"{path}: expected a regular Markdown file")
    return info


def read_snapshot(directory: str) -> dict[str, bytes]:
    """Read regular Markdown files recursively, preserving their original bytes."""
    root = Path(directory)
    try:
        return {name: (root / name).read_bytes() for name in snapshot_entries(directory)}
    except OSError as exc:
        raise InputError(f"cannot read snapshot {root}: {exc}") from exc


def snapshot_digest(snapshot: dict[str, bytes]) -> str:
    by_path = {path: hashlib.sha256(content).hexdigest() for path, content in snapshot.items()}
    return digest_text(json.dumps(by_path, sort_keys=True))


def _paths(value: object, source: str, snapshot: dict[str, bytes]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(path, str) for path in value):
        raise InputError(f"{source}: expected an array of relative paths")
    for path in value:
        if path in snapshot:
            continue  # Literal POSIX filenames can resemble Windows paths.
        if "\\" in path or "\x00" in path or PureWindowsPath(path).drive or {"", ".", ".."}.intersection(path.split("/")):
            raise InputError(f"{source}: expected a snapshot-relative path with / separators, got {path!r}")
    return sorted(set(value))


def read_event(path: str, after: dict[str, bytes]) -> Event:
    value = read_json_input(path, flag="--event")
    if not isinstance(value, dict):
        raise InputError(f"--event {path}: expected an object")
    event: Event = {}
    if "note" in value:
        note = value["note"]
        if not isinstance(note, str):
            raise InputError(f"--event {path} note: expected a string")
        try:
            note.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise InputError(f"--event {path} note: expected UTF-8 text") from exc
        event["note"] = note
    version = value.get("schema_version")
    if isinstance(version, str) and version.startswith("memory_event."):
        _verify_generated_event(path, value, after, event)
    if "scope" in value and "scope" not in event:
        scope = value["scope"]
        event["scope"] = None if scope is None else _paths(scope, f"--event {path} scope", after)
    return event


def _verify_generated_event(path: str, value: dict, after: dict[str, bytes], event: Event) -> None:
    from dokimi.artifacts import ArtifactValidationError, validate_artifact

    try:
        validate_artifact("memory_event", value)
    except ArtifactValidationError as exc:
        raise InputError(f"--event {path}: {exc}") from None
    if value["target_digest"] != snapshot_digest(after):
        event["scope"] = None
        event["scope_reason"] = "generated event targets a different snapshot"
    elif value["scope"] is None:
        event["scope"] = None
        event["scope_reason"] = "generated event scope is unknown: " + ", ".join(value["fallback_reasons"])


def read_protection(path: str, before: dict[str, bytes]) -> list[str]:
    paths = _paths(read_json_input(path, flag="--protect"), f"--protect {path}", before)
    if missing := sorted(set(paths) - before.keys()):
        raise InputError(f"--protect {path}: unknown BEFORE paths {missing!r}")
    return paths


def _paths_by_content(snapshot: dict[str, bytes], paths: list[str]) -> dict[bytes, list[str]]:
    matches: dict[bytes, list[str]] = defaultdict(list)
    for path in sorted(paths):
        matches[snapshot[path]].append(path)
    return matches


def compare(before: dict[str, bytes], after: dict[str, bytes]) -> PathChanges:
    added = sorted(after.keys() - before.keys())
    modified = sorted(path for path in before.keys() & after.keys() if before[path] != after[path])
    removed = sorted(before.keys() - after.keys())
    destinations = _paths_by_content(after, added + modified)
    moved = {path: destinations[before[path]] for path in removed if before[path] in destinations}
    return {"added": added, "modified": modified, "removed": removed, "moved": moved}


def retention(before: dict[str, bytes], after: dict[str, bytes], paths: list[str]) -> dict[str, Retention]:
    matches = _paths_by_content(after, list(after))
    result: dict[str, Retention] = {}
    for path in paths:
        content = before[path]
        if after.get(path) == content:
            result[path] = {"status": "unchanged", "paths": [path]}
        elif content in matches:
            result[path] = {"status": "relocated", "paths": matches[content]}
        else:
            result[path] = {"status": "review", "paths": []}
    return result


def _brief_reason(event: Event | None, after: dict[str, bytes]) -> tuple[Literal["scoped", "full"], str]:
    if event is None:
        return "full", "no event supplied"
    scope = event.get("scope")
    if scope is None:
        return "full", event.get("scope_reason", "event scope is unknown")
    if missing := sorted(set(scope) - after.keys()):
        return "full", f"event scope paths missing from AFTER: {missing!r}"
    return "scoped", "event scope is available" if scope else "event scope is empty"


def build_brief(directory: str, after: dict[str, bytes], changes: PathChanges, event: Event | None) -> Brief:
    mode, reason = _brief_reason(event, after)
    changed = sorted(changes["added"] + changes["modified"])
    if mode == "full":
        paths = sorted(after)
    else:
        scope = event.get("scope") if event else None
        reused = {path for matches in changes["moved"].values() for path in matches}
        paths = sorted((set(changed) - reused) | set(scope or ()))
    notes = {}
    for path in paths:
        try:
            notes[path] = after[path].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputError(f"{Path(directory) / path}: not UTF-8 text") from exc
    evidence = event.get("note", "") if event else ""
    published_event = None if event is None else event.copy()
    if published_event is not None:
        published_event.pop("scope_reason", None)
    return {
        "mode": mode,
        "reason": reason,
        "event": published_event,
        "changed_paths": changed,
        "missing_paths_for_review": changes["removed"],
        "moved": changes["moved"],
        "notes": notes,
        "file_count": len(notes),
        "payload_bytes": len(evidence.encode("utf-8", errors="strict")) + sum(len(after[path]) for path in paths),
    }
