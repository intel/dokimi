# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A Claude Code session log (``~/.claude/projects/<project>/<session>.jsonl``) -> prompt and tool events.

One JSON object per line. A prompt the user typed is a ``user`` record with text content.
A tool call is a ``tool_use`` block of an ``assistant`` record; its ``tool_result`` comes back
in a ``user`` record this reader skips. Records Claude Code injects itself (``isMeta``, such as
CLAUDE.md echoed into the context) are not prompts, nor is the summary Claude Code writes after a
compaction (``isCompactSummary``). A subagent's brief (a ``user`` record with
``isSidechain``) is the parent agent's words, not the user's, so it is not a prompt either; the
subagent's own tool calls still count as the agent acting. Claude Code writes a subagent's records to
``<session>/subagents/*.jsonl`` next to ``<session>.jsonl``; ``read_session_tree`` folds them into that session.

Tool inputs are kept as text for matching, except the bodies of an edit or a write, which would
echo file content into the match, and a ``prompt`` input (the brief a Task call sends a subagent),
which is the parent agent's words too. Nothing here calls a model.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from dokimi.digest_entries import children_matching
from dokimi.text_spans import replace_pairs
from dokimi.files import InputError, refuse_device

# Input keys whose value is file content or a model-facing brief, not the agent's intent: left out of an event's text.
_CONTENT_KEYS = frozenset({"old_string", "new_string", "content", "new_source", "edits",
                           "file_text", "old_str", "new_str"})  # the last three: Goose's editor tools
# a subagent call's ``prompt`` is the brief the subagent gets, not the agent's intent; other tools' ``prompt`` is input
_SUBAGENT_TOOLS = frozenset({"Task", "Agent"})
_PATH_KEYS = ("file_path", "path", "notebook_path")
# Markup a harness wraps around text it injects into a user turn; not the user's words.
# ``bash-stdout`` and ``bash-stderr`` hold what a ``!`` shell turn printed: output, not the user's words.
_INJECTED_TAG = r"(system-reminder|command-[a-z-]+|local-command-[a-z-]+|bash-stdout|bash-stderr)"
_INJECTED_OPEN, _INJECTED_CLOSE = re.compile(f"<{_INJECTED_TAG}>"), re.compile(f"</{_INJECTED_TAG}>")
# the record Claude Code writes when the user stops a turn or a tool call: the harness's words, not a prompt
_INTERRUPTED = re.compile(r"\[Request interrupted by user(?: for tool use)?\]")
_ERROR_LIMIT = 20


class SessionError(ValueError):
    """The file is not a session log this module can read."""


@dataclass(frozen=True)
class Event:
    """One thing that happened in a session, in file order."""

    kind: str  # "prompt": the user typed it; "tool": the agent called a tool
    text: str  # a prompt's text, or a tool call's string inputs (no file bodies)
    command: str = ""  # a Bash call's command line
    paths: tuple[str, ...] = ()  # file paths a tool call named
    timestamp: str = field(default="", compare=False)  # the record's ISO time, when it has one
    uuid: str = field(default="", compare=False)  # the record's id: a resumed log repeats it
    tool_name: str = field(default="", compare=False)
    tool_id: str = field(default="", compare=False)


@dataclass
class Session:
    """The events of one session log, plus the lines that could not be read."""

    name: str
    events: list[Event] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    errors_dropped: int = 0  # problems past the limit on ``errors``: counted, not listed
    sidechain_only: bool = False  # every prompt and tool record is a subagent's: a transcript without its session
    record_ids: set[str] = field(default_factory=set, compare=False)  # includes records without projected events


def read_session(path: Path, *, memory_signals: bool = False) -> Session:
    try:
        refuse_device(path)
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except InputError as exc:
        raise SessionError(str(exc)) from exc
    except OSError as exc:
        raise SessionError(f"cannot read {path}: {exc}") from exc
    session = parse_session(raw, str(path), memory_signals=memory_signals)
    if not session.events and not session.record_ids:
        raise SessionError(f"{path}: no prompt and no tool call; is it a Claude Code session log?")
    return session


def subagent_files(path: Path) -> list[Path]:
    """The subagent transcripts Claude Code wrote for the session log ``path``: none when it has no ``subagents``
    directory; a ``subagents`` directory that cannot be listed raises SessionError."""
    if path.suffix != ".jsonl":
        return []
    directory = path.parent / path.stem / "subagents"
    try:
        return children_matching(directory, "*.jsonl")
    except OSError as exc:
        raise SessionError(f"cannot read {directory}: {exc}") from exc


def read_session_tree(path: Path, *, memory_signals: bool = False) -> Session:
    """A session log with its subagents' transcripts folded in, in time order: their tool calls are the agent acting.
    A ``subagents`` directory that cannot be listed is an error of the session, as an unreadable transcript is."""
    session = read_session(path, memory_signals=memory_signals)
    try:
        subagents = subagent_files(path)
    except SessionError as exc:
        add_error(session, str(exc))
        subagents = []
    for sub in subagents:
        try:
            child = read_session(sub, memory_signals=memory_signals)
            session.events.extend(child.events)
            if memory_signals:
                session.record_ids.update(child.record_ids)
                for error in child.errors:
                    add_error(session, error)
                session.errors_dropped += child.errors_dropped
        except SessionError as exc:
            add_error(session, str(exc))
    session.events[:] = in_time_order(session.events)
    return session


def in_time_order(events: list[Event]) -> list[Event]:
    """The events sorted by time when every one has a timestamp, else in the order given."""
    return sorted(events, key=lambda e: e.timestamp) if all(e.timestamp for e in events) else events


def merge_repeats(sessions: list[Session]) -> tuple[list[Session], list[str]]:
    """Logs that share a record ``uuid`` as one session, each record once: a resumed or forked log repeats the records
    of the session it continues. Also a note per log merged into an earlier one."""
    root = list(range(len(sessions)))
    owner: dict[str, int] = {}
    for i, session in enumerate(sessions):
        for uuid in session.record_ids | {e.uuid for e in session.events if e.uuid}:
            a, b = _root(root, owner.setdefault(uuid, i)), _root(root, i)
            root[max(a, b)] = min(a, b)
    groups: dict[int, list[Session]] = {}
    for i, session in enumerate(sessions):
        groups.setdefault(_root(root, i), []).append(session)
    merged, notes = [], []
    for first, *rest in groups.values():
        events, seen = list(first.events), {e.uuid for e in first.events}
        record_ids = first.record_ids.copy()
        for session in rest:
            events += [e for e in session.events if not e.uuid or e.uuid not in seen]
            seen |= {e.uuid for e in session.events}
            record_ids.update(session.record_ids)
            notes.append(f"{session.name}: repeats records of {first.name} (a resumed or forked session); read as one")
        errors = [e for s in (first, *rest) for e in s.errors]  # #938: a merged log's skipped records still count
        sidechain_only = all(session.sidechain_only for session in (first, *rest))
        merged.append(Session(first.name, in_time_order(events), errors,
                              sidechain_only=sidechain_only, record_ids=record_ids) if rest else first)
    return merged, notes


def _root(root: list[int], i: int) -> int:
    while root[i] != i:
        i = root[i]
    return i


def parse_session(raw: str, name: str = "", *, memory_signals: bool = False) -> Session:
    session = Session(name=name)
    turns = sidechain = 0
    for n, line in enumerate(raw.split("\n"), 1):  # not splitlines(): it breaks at a raw U+2028
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):  # JSONDecodeError, an over-long integer, deep nesting
            add_error(session, f"line {n}: not JSON")
            continue
        if not isinstance(rec, dict):
            add_error(session, f"line {n}: not a JSON object")
            continue
        problem = _shape_problem(rec)
        if memory_signals and problem is None:
            problem = _result_problem(rec)
        if problem:
            add_error(session, f"line {n}: {problem}")
            continue
        if rec.get("type") in ("user", "assistant"):
            turns += 1
            sidechain += bool(rec.get("isSidechain"))
        stamp, uuid = (v if isinstance(v, str) else "" for v in (rec.get("timestamp"), rec.get("uuid")))
        if memory_signals and uuid and rec.get("type") in ("user", "assistant", "system", "attachment"):
            session.record_ids.add(uuid)
        events = _events_of(rec)
        if memory_signals:
            events.extend(_memory_events(rec))
        session.events.extend(replace(e, timestamp=stamp, uuid=uuid) if stamp or uuid else e for e in events)
    session.sidechain_only = turns > 0 and sidechain == turns
    return session


def prompt_text(raw: str) -> str:
    """The user's own words: harness markup removed, edges trimmed. An interruption marker alone is no words."""
    text = replace_pairs(raw, _INJECTED_OPEN, _INJECTED_CLOSE, lambda _: " ").strip()
    return "" if _INTERRUPTED.fullmatch(text) else text


def add_error(session: Session, message: str) -> None:
    if len(session.errors) < _ERROR_LIMIT:
        session.errors.append(message)
    else:
        session.errors_dropped += 1


def _shape_problem(rec: dict[str, Any]) -> str | None:
    """What is wrong with a prompt or tool record's message, if anything. Other record types (summaries, and
    tool results, which are user records of tool_result blocks) are recognized and not checked here."""
    if rec.get("type") not in ("user", "assistant"):
        return None
    message = rec.get("message")
    if message is None:
        return None
    if not isinstance(message, dict):
        return "message is not an object"
    content = message.get("content")
    if content is not None and not isinstance(content, (str, list)):
        return "message content is not text or a list of blocks"
    return None


def _events_of(rec: dict[str, Any]) -> list[Event]:
    if rec.get("isMeta") or rec.get("isCompactSummary"):  # the summary after a compaction retells the session
        return []
    message = rec.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if rec.get("type") == "user":
        if rec.get("isSidechain"):
            return []
        text = prompt_text(_text_of(content))
        return [Event("prompt", text)] if text else []
    if rec.get("type") == "assistant" and isinstance(content, list):
        return [tool_event(b.get("input"), b.get("name"), b.get("id")) for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use"]
    return []


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


def tool_event(tool_input: Any, name: Any = None, tool_id: Any = None) -> Event:
    args = tool_input if isinstance(tool_input, dict) else {}
    subagent = isinstance(name, str) and name in _SUBAGENT_TOOLS
    dropped = _CONTENT_KEYS | {"prompt"} if subagent else _CONTENT_KEYS
    strings = [v for k, v in args.items() if k not in dropped and isinstance(v, str)]
    raw_command = args.get("command")
    command = raw_command if isinstance(raw_command, str) else ""
    paths = tuple(args[k] for k in _PATH_KEYS if isinstance(args.get(k), str))
    return Event("tool", " ".join(strings), command=command, paths=paths,
                 tool_name=name if isinstance(name, str) else "", tool_id=tool_id if isinstance(tool_id, str) else "")


def _memory_events(rec: dict[str, Any]) -> list[Event]:
    """Preserve explicit injection paths and successful result IDs for memory usage."""
    attachment = rec.get("attachment")
    if rec.get("type") == "attachment" and isinstance(attachment, dict):
        return _injection_events(attachment)
    return [Event("tool_success", "", tool_id=block["tool_use_id"]) for block in _tool_results(rec)
            if isinstance(block.get("tool_use_id"), str) and block.get("is_error", False) is False]


def _injection_events(attachment: dict[str, Any]) -> list[Event]:
    paths = _injected_paths(attachment)
    events = [Event("memory_injection", "", paths=paths)] if paths else []
    kind = attachment.get("type")
    if kind == "nested_memory" and not paths:
        events.append(Event("memory_gap", ""))
    if kind == "relevant_memories":
        memories = attachment.get("memories")
        if not isinstance(memories, list) or len(paths) != len(memories):
            events.append(Event("memory_gap", ""))
    return events


def _injected_paths(attachment: dict[str, Any]) -> tuple[str, ...]:
    kind = attachment.get("type")
    if kind == "nested_memory" and isinstance(path := attachment.get("path"), str):
        return (path,)
    if kind == "relevant_memories" and isinstance(memories := attachment.get("memories"), list):
        return tuple(memory["path"] for memory in memories
                     if isinstance(memory, dict) and isinstance(memory.get("path"), str))
    return ()


def _tool_results(rec: dict[str, Any]) -> list[dict[str, Any]]:
    message = rec.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if rec.get("type") != "user" or not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict) and block.get("type") == "tool_result"]


def _result_problem(rec: dict[str, Any]) -> str | None:
    if any(not isinstance(block.get("is_error", False), bool) for block in _tool_results(rec)):
        return "tool result is_error flag is not a boolean"
    return None
