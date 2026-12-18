# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Versioned exports of agent memory and the Markdown snapshots used by Dream."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Literal, TypedDict

from dokimi import artifacts
from dokimi.digest_entries import children_matching
from dokimi.files import InputError, read_json_input
from dokimi.memory.snapshots import entry_stat, read_snapshot
from dokimi.write_probe import can_write

Adapter = Literal["claude-code", "openclaw", "letta"]
Notes = dict[str, bytes]
_DAILY_NOTE = re.compile(r"memory/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md")
_BAD_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]')
_DEVICE = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)")


class Snapshot(TypedDict):
    sha256: str
    notes: dict[str, str]


def _portable_component(name: str) -> bool:
    return bool(name and name not in (".", "..") and not name.endswith((" ", "."))
                and not _BAD_NAME.search(name) and not _DEVICE.match(name))


def check_path(path: str) -> None:
    """A portable relative Markdown path that is safe to materialize."""
    text_bytes(path, repr(path))
    if (not path.lower().endswith(".md") or PureWindowsPath(path).drive
            or not all(map(_portable_component, path.split("/")))):
        raise InputError(f"not a portable snapshot-relative Markdown path: {path!r}")


def text_bytes(text: str, context: str) -> bytes:
    try:
        return text.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise InputError(f"{context}: not UTF-8 text") from exc


def snapshot(notes: Notes) -> Snapshot:
    texts: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    for path, data in sorted(notes.items()):
        check_path(path)
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            if prefixes.setdefault(prefix.casefold(), prefix) != prefix:
                raise InputError(f"snapshot has names that collide on a case-insensitive filesystem: {prefix!r}")
            if depth < len(parts) and prefix in notes:
                raise InputError(f"snapshot path is both a file and a directory: {prefix!r}")
        try:
            texts[path] = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputError(f"{path}: not UTF-8 text") from exc
    serialized = json.dumps(texts, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return {"sha256": hashlib.sha256(serialized.encode("ascii")).hexdigest(), "notes": texts}


def unpack(value: Snapshot) -> Notes:
    notes = {path: text_bytes(text, path) for path, text in value["notes"].items()}
    if snapshot(notes)["sha256"] != value["sha256"]:
        raise InputError("snapshot content does not match its SHA-256")
    return notes


def _letta(source: str) -> Notes:
    value = read_json_input(source)
    if not isinstance(value, list):
        raise InputError("Letta export must be a JSON array of core memory blocks")
    notes: Notes = {}
    for block in value:
        if not isinstance(block, dict) or not all(isinstance(block.get(k), str) for k in ("id", "label", "value")):
            raise InputError("each Letta block must have string id, label and value fields")
        identifier = block["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            raise InputError(f"invalid Letta block ID: {identifier!r}")
        path = f"blocks/{identifier}.md"
        if path in notes:
            raise InputError(f"duplicate Letta block ID: {identifier!r}")
        notes[path] = text_bytes(f"# {block['label']}\n\n{block['value']}", path)
    return notes


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _openclaw(source: str) -> Notes:
    root = Path(source)
    try:
        if not source or not stat.S_ISDIR(entry_stat(root).st_mode):
            raise InputError(f"{source!r}: expected an OpenClaw workspace directory")
        index = root / "MEMORY.md"
        daily = root / "memory"
        paths = []
        if _present(index):
            paths.append(index)
        if _present(daily):
            if not stat.S_ISDIR(entry_stat(daily).st_mode):
                raise InputError(f"{daily}: expected a directory")
            paths.extend(path for path in children_matching(daily, "*.md")
                         if _DAILY_NOTE.fullmatch(path.relative_to(root).as_posix()))
        notes = {}
        for path in paths:
            if not stat.S_ISREG(entry_stat(path).st_mode):
                raise InputError(f"{path}: expected a regular Markdown file")
            notes[path.relative_to(root).as_posix()] = path.read_bytes()
        return notes
    except OSError as exc:
        raise InputError(f"cannot read OpenClaw workspace {root}: {exc}") from exc


def ingest(adapter: Adapter, source: str) -> Snapshot:
    if adapter == "letta":
        return snapshot(_letta(source))
    return snapshot(_openclaw(source) if adapter == "openclaw" else read_snapshot(source))


def baseline(path: str) -> Notes:
    if Path(path).is_dir():
        return read_snapshot(path)
    record = artifacts.load_artifact("memory_snapshot", path)
    if record["adapter"] != "claude-code":
        raise InputError("the previous Dream snapshot must be from the claude-code adapter")
    return unpack(record["snapshot"])


def check_output(path: Path, *inputs: str) -> None:
    """Refuse, before any paid call, an artifact path that exists, lies in an input or cannot be saved: ``save`` makes
    the missing parents and a staging directory in the parent, so the nearest existing ancestor must take a directory."""
    if path.is_symlink() or path.exists():
        raise InputError(f"{path}: choose a new artifact path")
    resolved = path.resolve()
    for source in inputs:
        root = Path(source).resolve()
        if resolved.is_relative_to(root):
            raise InputError(f"{path}: choose an artifact path outside the inputs")
    ancestor = path.absolute().parent  # as save walks it: a dangling link is there, and is no folder
    while not os.path.lexists(ancestor) and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not ancestor.is_dir() or not can_write(ancestor, make_dir=True):
        raise InputError(f"cannot write {path}: {ancestor} takes no new directory")


def save(kind: str, path: Path, data: dict) -> None:
    check_output(path)
    record = artifacts.stamp(kind, data)
    artifacts.validate_artifact(kind, record)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent, prefix=".dokimi-memory-") as work:
            staged = Path(work) / "artifact.json"
            staged.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8", errors="replace")
            staged.chmod(0o600)
            os.link(staged, path)
    except FileExistsError as exc:
        raise InputError(f"{path}: choose a new artifact path") from exc
    except OSError as exc:
        raise InputError(f"cannot publish {path}: {exc}") from exc
