# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Project session evidence into an event for a frozen memory brief."""

from __future__ import annotations

import json
import ntpath
import posixpath
import re
from collections import defaultdict, deque
from collections.abc import Iterator
from pathlib import Path, PurePath, PureWindowsPath
from typing import TypedDict

from dokimi.context.session_log import Event, Session
from dokimi.memory.blocks import wikilink_targets
from dokimi.memory.snapshots import PathChanges, compare, read_snapshot, snapshot_digest
from dokimi.memory.store import INDEX_NAME, MemoryStore, parse_entry, prose_lines, slug
from dokimi.memory.usage import memory_roots, read_memory_logs

_PROMPT_REF = re.compile(r"(?<!`)`memory:([^`\r\n]*)`(?!`)")


class Evidence(TypedDict):
    note: str
    scope: list[str] | None
    target_digest: str
    paths: dict[str, list[str]]
    fallback_reasons: list[str]
    logs: int
    sessions: int
    read_errors: int


def _record(paths: dict[str, set[str]], name: str, reason: str, snapshot: dict[str, bytes],
            gaps: set[str]) -> None:
    if name in snapshot:
        paths[name].add(reason)
    else:
        gaps.add("missing_session_path")


def _relative(raw: str, roots: tuple[PurePath, ...]) -> str | None:
    for root in roots:
        path = type(root)(raw)
        if not path.is_absolute():
            continue
        normalize = ntpath.normpath if isinstance(root, PureWindowsPath) else posixpath.normpath
        normalized = type(root)(normalize(raw))
        if normalized.is_relative_to(root):
            return normalized.relative_to(root).as_posix()
        if path.is_relative_to(root):
            # Preserve a gap for a path that names the root but traverses out of it.
            return path.relative_to(root).as_posix()
    return None


def _note_suffix(path: PurePath, known: set[PurePath]) -> bool:
    return any(type(path)(*path.parts[start:]) in known for start in range(1, len(path.parts)))


def _mentions_root(text: str, roots: tuple[PurePath, ...]) -> bool:
    for root in roots:
        windows = isinstance(root, PureWindowsPath)
        value = text.replace("\\", "/") if windows else text
        name = root.as_posix()
        pattern = rf"(?<![\w./-]){re.escape(name)}"
        if not name.endswith("/"):
            pattern += r"(?=/|$|[\s\"';|&)])"
        if re.search(pattern, value, re.IGNORECASE if windows else 0):
            return True
    return False


def _has_unresolved_access(event: Event, roots: tuple[PurePath, ...]) -> bool:
    if event.kind != "tool":
        return False
    if event.tool_name in {"Grep", "Glob"} and any(_relative(path, roots) is not None for path in event.paths):
        return True
    if event.tool_name == "Glob":
        return _mentions_root(event.text, roots)
    return event.tool_name == "Bash" and _mentions_root(event.command, roots)


def _read_sources(event: Event, succeeded: set[str], roots: tuple[PurePath, ...],
                  known: set[PurePath], gaps: set[str]) -> list[tuple[str, str]]:
    if event.kind == "memory_injection":
        reason = "injection"
    elif event.kind == "tool" and event.tool_name == "Read":
        reason = "read"
    else:
        if _has_unresolved_access(event, roots):
            gaps.add("unresolved_access")
        return []
    if not event.paths:
        gaps.add("unresolved_access")
    found = []
    for raw in event.paths:
        name = _relative(raw, roots)
        if name is None:
            path = type(roots[0])(raw)
            confirmed = reason == "injection" or event.tool_id in succeeded
            if not path.is_absolute() or (confirmed and known and _note_suffix(path, known)):
                gaps.add("unresolved_access")
        elif reason == "read" and event.tool_id not in succeeded:
            gaps.add("unconfirmed_read")
        else:
            found.append((name, reason))
    return found


def _session_paths(session: Session, roots: tuple[PurePath, ...], known: set[PurePath],
                   gaps: set[str]) -> Iterator[tuple[str, str]]:
    succeeded = {event.tool_id for event in session.events if event.kind == "tool_success" and event.tool_id}
    for event in session.events:
        if event.kind == "memory_gap":
            gaps.add("unresolved_injection")
        elif event.kind == "prompt":
            yield from ((ref, "prompt_reference") for ref in _PROMPT_REF.findall(event.text))
        else:
            yield from _read_sources(event, succeeded, roots, known, gaps)


def _changed_paths(changes: PathChanges) -> dict[str, set[str]]:
    paths: dict[str, set[str]] = defaultdict(set)
    for reason, names in (("added", changes["added"]), ("modified", changes["modified"])):
        for path in names:
            paths[path].add(reason)
    for destinations in changes["moved"].values():
        for path in destinations:
            paths[path].add("move_destination")
    return paths


def _markdown_path(note: str, target: str) -> str:
    if target.startswith(("/", "\\")) or PureWindowsPath(target).drive:
        return ""
    return posixpath.normpath(posixpath.join(posixpath.dirname(note), target))


def _wiki_path(target: str, snapshot: dict[str, bytes], slugs: dict[str, set[str]]) -> str:
    if target in snapshot:
        return target
    candidates = slugs.get(slug(target), set())
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _dependencies(path: str, snapshot: dict[str, bytes], slugs: dict[str, set[str]], gaps: set[str]) -> set[str]:
    try:
        text = snapshot[path].decode("utf-8-sig")
    except UnicodeDecodeError:
        gaps.add("unreadable_note")
        return set()
    if path == INDEX_NAME:  # The index catalogs the store rather than depending on every topic.
        return set()
    body = parse_entry(path, text).body
    links = {_markdown_path(path, target) for _, target, checked in MemoryStore.markdown_targets(body)
             if checked and target.lower().endswith(".md")}
    links.update(_wiki_path(target, snapshot, slugs) for _, target in wikilink_targets(prose_lines(body)))
    return links


def _expand(paths: dict[str, set[str]], snapshot: dict[str, bytes], gaps: set[str]) -> None:
    slugs: dict[str, set[str]] = defaultdict(set)
    for path, content in snapshot.items():
        slugs[slug(posixpath.basename(path))].add(path)
        if content.startswith((b"---", b"\xef\xbb\xbf---")):
            try:
                name = parse_entry(path, content.decode("utf-8-sig")).name
            except UnicodeDecodeError:
                continue  # Report the gap if this note enters the scope.
            if name:
                slugs[slug(name)].add(path)
    pending = deque(sorted(paths))
    while pending:
        path = pending.popleft()
        for dependency in sorted(_dependencies(path, snapshot, slugs, gaps)):
            if dependency not in snapshot:
                gaps.add("unresolved_note_link")
                continue
            if dependency not in paths:
                pending.append(dependency)
            paths[dependency].add("note_link")


def _evidence_text(paths: dict[str, list[str]]) -> str:
    lines = ["Observed memory paths from Claude Code logs and snapshot changes."]
    lines.extend(f"- {json.dumps(path)} ({', '.join(reasons)})" for path, reasons in paths.items())
    return "\n".join(lines)


def report(before_dir: str, after_dir: str, logs: list[str], source: str | None) -> Evidence:
    before, after = read_snapshot(before_dir), read_snapshot(after_dir)
    changes = compare(before, after)
    paths = _changed_paths(changes)
    roots = memory_roots(Path(after_dir), source)
    known = {type(roots[0])(path) for path in after} if source is None else set()
    sessions, log_count, omitted = read_memory_logs(logs)
    gaps = {"log_read_errors"} if omitted else set()
    if set(changes["removed"]) - changes["moved"].keys():
        gaps.add("unpaired_removal")
    for session in sessions:
        for path, reason in _session_paths(session, roots, known, gaps):
            _record(paths, path, reason, after, gaps)
    if paths:
        _expand(paths, after, gaps)
    else:
        gaps.add("no_path_evidence")
    provenance = {path: sorted(reasons) for path, reasons in sorted(paths.items())}
    return {
        "note": _evidence_text(provenance),
        "scope": None if gaps else list(provenance),
        "target_digest": snapshot_digest(after),
        "paths": provenance,
        "fallback_reasons": sorted(gaps),
        "logs": log_count,
        "sessions": len(sessions),
        "read_errors": omitted,
    }
