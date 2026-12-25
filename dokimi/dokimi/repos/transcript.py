# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The normalized run record and the helpers every trace format shares.

Kept apart from :mod:`dokimi.repos.events` so the per-harness converters can import
these without importing the dispatcher that imports them back.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from dokimi.process_io import utf8_bytes
from dokimi.repos.event_format import EVENT_VERSION, followed_path, plain_path

OUTPUT_LIMIT = 8192
OUTPUT_KEEP = 4096


# Converter and runner notices that do not indicate discarded trace lines.
TRACE_NOTICES = ("process metrics failed", "probe matching failed", "choice matching failed",
                 "turn.failed: ", "error: ", "result num_turns ")


@dataclass
class Transcript:
    """What one harness run produced, in harness-independent form."""

    answer: str = ""
    agent_messages: list[str] = field(default_factory=list)  # codex: every agent message in order; answer is the last
    events: list[dict[str, Any]] = field(default_factory=list)
    unknown_reads: int = 0  # relative shell reads at a directory the converter could not follow: no read event
    cost_usd: float | None = None
    num_turns: int | None = None
    result_seen: bool = False  # the harness wrote its final result record, so the agent started
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    usage_scope: str | None = None  # "tree": tokens include subagents and helper models; "main": parent only
    first_prompt_tokens: int | None = None  # the first main-thread call's prompt; None for a format without usage
    subagent_calls: int | None = None  # counted once the harness's result record is seen
    is_error: bool = False
    harness_version: str | None = None
    result_subtype: str | None = None
    plugins: list[str] = field(default_factory=list)  # loaders the harness reported at start-up
    errors: list[str] = field(default_factory=list)
    dropped_lines: int = 0  # trace lines that did not parse or were of no known shape: their events are missing
    init_model: str | None = None  # the model the harness says it starts with (``system``/``init``)
    answered_by: set[str] = field(default_factory=set)  # ``message.model`` of the main thread's replies
    added_text: list[tuple[dict[str, Any], str]] = field(default_factory=list)  # edit event, the text it adds (choices.py)
    start_record: dict[str, Any] = field(default_factory=dict)  # the start-up record as printed (run_context reads it)
    final_record: dict[str, Any] = field(default_factory=dict)  # the closing record as printed (run_context reads it)
    stop_reasons: list[str] = field(default_factory=list)  # ``stop_reason`` of each main-thread reply that carried one
    output_tokens_complete: bool = False  # every turn or model contributing to the reported total has a count
    completed_read_paths: set[str] = field(default_factory=set)  # tools with an observed successful result
    command_results: list[dict[str, Any]] = field(default_factory=list)  # in result order, which can differ from start order

    def model_resolved(self) -> str | list[str] | None:
        """The model that answered: one name, a sorted list when several did, ``None`` when the trace cannot tell.

        The replies' own ``message.model`` wins; the harness's ``init`` model stands in for a run with no reply.
        """
        found = sorted(self.answered_by) or ([self.init_model] if self.init_model else [])
        return (found[0] if len(found) == 1 else found) if found else None

    def reads(self, resolve: Callable[[str], str | None] | None = None, *, require_success: bool = False) -> set[str]:
        """The paths the agent was shown (:func:`shown_read`); a refused or failed read stays in the events only.

        ``require_success`` also excludes reads without a successful completion record.
        A ``..`` is taken by name unless ``resolve`` (the workspace's links) follows a link before it (:func:`followed_path`)."""
        paths = self.completed_read_paths if require_success else (
            e["path"] for e in self.events if shown_read(e) and e.get("path"))
        return {followed_path(path, resolve) for path in paths}

    def events_jsonl(self, events: list[dict[str, Any]] | None = None) -> str:
        return "".join(json.dumps({**e, "v": EVENT_VERSION}, sort_keys=True) + "\n"
                       for e in (self.events if events is None else events))


def shown_read(event: dict[str, Any]) -> bool:
    """A read event that showed the agent its file: not refused (``denied``), not failed (``rc`` 0, or no result)."""
    return event.get("kind") == "read" and not event.get("denied") and event.get("rc") in (0, None)


def clip_output(text: str) -> tuple[str, bool]:
    """``text`` kept whole up to :data:`OUTPUT_LIMIT` UTF-8 bytes, else its head and tail.

    A surrogate pair is joined and a lone surrogate becomes ``?`` (:func:`dokimi.process_io.utf8_bytes`)."""
    data = utf8_bytes(text)
    if len(data) <= OUTPUT_LIMIT:
        return data.decode("utf-8"), False
    head = data[:OUTPUT_KEEP].decode("utf-8", "ignore")
    tail = data[-OUTPUT_KEEP:].decode("utf-8", "ignore")
    # A character cut at either end is dropped whole, so count what was really left out.
    omitted = len(data) - len(head.encode("utf-8", errors="replace")) - len(tail.encode("utf-8", errors="replace"))
    return f"{head}\n[... {omitted} bytes omitted ...]\n{tail}", True


def relative_path(path: str, workdir: str | None) -> str:
    """``path`` relative to ``workdir`` in POSIX form; POSIX and Windows paths both work."""
    if not workdir:
        return path
    for flavour in (PurePosixPath, PureWindowsPath):
        target, base = flavour(path), flavour(workdir)
        if target.is_absolute() and target.is_relative_to(base):
            return target.relative_to(base).as_posix()
    return path


def _from_cwd(path: str, cwd: str) -> str:
    """A tool's relative ``path`` joined to ``cwd``, the workspace-relative directory the CLI started in.

    An absolute path and a drive-relative one (``C:foo``) are returned as written.
    """
    win = PureWindowsPath(path)
    # read as a Windows CLI means it, whatever OS converts the trace: a drive-relative path (C:foo) has a
    # drive but is not absolute, and is relative to that drive's current directory, not to cwd
    drive_letter = win.drive[:1].isascii() and win.drive[:1].isalpha()
    if not cwd or path.startswith("/") or win.is_absolute() or drive_letter:
        return path
    # a Windows CLI separates with backslashes, which posixpath keeps as part of a name
    return plain_path(posixpath.join(cwd, win.as_posix()))


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
