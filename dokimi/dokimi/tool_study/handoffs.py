# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Join Claude Code agent requests and child outcomes within one stream."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from dokimi.files import InputError

from .collect import text_input

_FAILURES = ("failed", "stopped", "cancelled", "canceled", "error")


def _id(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _blocks(record: dict, kind: str) -> list[dict]:
    content = _object(record.get("message")).get("content")
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind]


@dataclass
class _Evidence:
    requests: set[tuple[str, str | None]] = field(default_factory=set)
    starts: set[str] = field(default_factory=set)
    launches: set[str] = field(default_factory=set)
    done: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    result_ids: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    error: bool = False

    def system(self, record: dict) -> None:
        task = _id(record.get("task_id"))
        if not task:
            return
        if record.get("subtype") == "task_started":
            self.starts.add(task)
        elif record.get("subtype") == "task_notification":
            if record.get("status") == "completed":
                self.done.add(task)
            elif record.get("status") in _FAILURES:
                self.failed.add(task)

    def result(self, result: dict, error: bool) -> None:
        status = result.get("status")
        self.error |= error or status in _FAILURES
        task = _id(result.get("agentId"))
        if task:
            self.result_ids.add(task)
        if status == "async_launched" and result.get("isAsync") is True and task:
            self.launches.add(task)
        name = _id(result.get("agentType"))
        if status == "completed" and name:
            self.names.add(name)

    def summary(self, slots: dict[str, int]) -> dict:
        tasks = self.starts | self.result_ids
        task = next(iter(tasks)) if len(tasks) == 1 else None
        notification = bool(self.done & self.starts)
        success = bool(self.names) or notification
        failure = self.error or bool(self.failed & self.starts)
        conflict = len(tasks) > 1 or len(self.names) > 1 or len(self.requests) > 1 or (success and failure)
        requested = next(iter(self.requests))[1] if len(self.requests) == 1 else None
        return {
            "task": slots.setdefault(task, len(slots)) if task else None,
            "started": bool(self.starts), "async_launched": bool(self.launches),
            "named_completion": bool(self.names), "notification_completion": notification,
            "name_matches": requested in self.names if requested and len(self.names) == 1 else None,
            "conflict": conflict, "status": _status(success, failure, conflict),
        }


def _status(success: bool, failure: bool, conflict: bool) -> str:
    if conflict:
        return "unknown"
    if success:
        return "completed"
    return "failed" if failure else "unknown"


@dataclass
class _Stream:
    evidence: dict[tuple[str | None, str], _Evidence] = field(default_factory=dict)
    slots: dict[str, int] = field(default_factory=dict)
    sessions: set[str] = field(default_factory=set)
    missing_ids: int = 0

    def item(self, parent: str | None, value: object) -> _Evidence | None:
        call = _id(value)
        if not call:
            self.missing_ids += 1
            return None
        self.slots.setdefault(call, len(self.slots))
        return self.evidence.setdefault((parent, call), _Evidence())

    def assistant(self, parent: str | None, record: dict) -> None:
        for block in _blocks(record, "tool_use"):
            if block.get("name") in ("Agent", "Task"):
                if item := self.item(parent, block.get("id")):
                    name = _id(_object(block.get("input")).get("subagent_type"))
                    item.requests.add((block["name"], name))

    def user(self, parent: str | None, record: dict) -> None:
        blocks = _blocks(record, "tool_result")
        # A record-wide result cannot identify a single block in a batch.
        result = _object(record.get("tool_use_result")) if len(blocks) == 1 else {}
        for block in blocks:
            if item := self.item(parent, block.get("tool_use_id")):
                item.result(result, block.get("is_error") is True)

    def accept(self, record: dict) -> None:
        parent = record.get("parent_tool_use_id")
        if parent is None:
            if session := _id(record.get("session_id")):
                self.sessions.add(session)
        elif not _id(parent):
            raise InputError("invalid parent_tool_use_id in Claude trace")
        else:
            self.slots.setdefault(parent, len(self.slots))
        kind = record["type"]
        if kind == "assistant":
            self.assistant(parent, record)
        elif kind == "user":
            self.user(parent, record)
        elif kind == "system" and record.get("subtype") in ("task_started", "task_notification"):
            if item := self.item(parent, record.get("tool_use_id")):
                item.system(record)

    def rows(self) -> list[dict]:
        tasks: dict[str, int] = {}
        return [{"parent": self.slots[parent] if parent else None, "call": self.slots[call], **item.summary(tasks)}
                for (parent, call), item in self.evidence.items() if item.requests]


def _counts(rows: list[dict]) -> dict:
    completed = [r for r in rows if r["status"] == "completed"]
    return {"requested": len(rows), "completed": len(completed),
            "async_launched": sum(r["async_launched"] for r in rows),
            "async_completed": sum(r["async_launched"] and r["notification_completion"] for r in completed),
            "failed": sum(r["status"] == "failed" for r in rows),
            "unknown": sum(r["status"] == "unknown" for r in rows)}


def handoffs(records: Iterable[dict]) -> dict:
    """Summarize one raw Claude Code stream without emitting any payload or identifier."""
    stream = _Stream()
    count = 0
    for count, record in enumerate(records, 1):
        if not isinstance(record, dict) or not _id(record.get("type")):
            raise InputError(f"event {count}: expected a Claude event with type")
        stream.accept(record)
    if not count:
        raise InputError("empty Claude trace")
    if len(stream.sessions) > 1:
        raise InputError("expected one root session per Claude trace")
    rows = stream.rows()
    return {"calls": rows, "missing_ids": stream.missing_ids,
            "root": _counts([r for r in rows if r["parent"] is None]),
            "nested": _counts([r for r in rows if r["parent"] is not None])}


def _records(path: Path) -> Iterator[dict]:
    for number, line in enumerate(text_input(path).split("\n"), 1):
        if line.strip():
            try:
                yield json.loads(line)
            except (ValueError, RecursionError) as exc:
                raise InputError(f"line {number}: invalid Claude event JSON") from exc


def read_handoffs(path: Path) -> dict:
    try:
        return handoffs(_records(path))
    except InputError as exc:
        raise InputError(f"{path}: {exc}") from exc
