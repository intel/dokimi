# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Harness traces -> the normalized ``events.jsonl`` of the repository contract (§4.1).

Graders and probes read only these events, never a harness-specific trace:

    {"t": 12.4, "kind": "command", "text": "bazel test //x", "rc": 0}
    {"t": 3.1,  "kind": "read",    "path": "AGENTS.md"}
    {"t": 5.0,  "kind": "edit",    "path": "src/foo.cpp"}
    {"t": 20.2, "kind": "tool",    "name": "WebFetch", "denied": true}
    {"t": 2.0,  "kind": "tool",    "name": "Skill", "skill": "lint-fix"}
    {"t": 4.0,  "kind": "probe",   "target": "cpu", "pattern": "nproc", "text": "nproc", "rc": 0}

A ``probe`` event follows the ``command`` event of a command that asks the host for its facts, one per
pattern it matches (:mod:`dokimi.repos.probes`, contract §4.1). A ``choice`` event follows the ``command`` or
``edit`` event of an install, import, use or removal of a named candidate (:mod:`dokimi.repos.choices`).

``t`` is seconds since the first timestamped trace line, or ``null`` when the
format has no timestamps. Paths inside the workspace are made relative to it.
A command event carries ``output`` when the harness returned one: over
:data:`OUTPUT_LIMIT` bytes it keeps the first and last :data:`OUTPUT_KEEP`
bytes, and ``output_truncated`` says whether that happened. An event a
subagent made carries ``agent``: the id of the parent's tool call that started it.

A shell command that only prints files (:func:`~dokimi.repos.shell_walk.shell_reads`) also gives a
``read`` event per file, before its ``command`` event: a Codex or Copilot shell command, and
Claude Code's ``Bash`` tool. A glob operand of such a command gives no ``read`` event: its ``command`` event lists it in
``globbed``, a relative one left out as a relative read is after the shell moved. Claude Code keeps the shell's directory from one ``Bash`` call to the
next, so once any call ran a ``cd`` in that shell (not in a subshell, a pipeline or a background
job), or called a function that it defined with a ``cd`` in its body, later relative
reads are not recorded, the parent's and every subagent's alike: subagents may
share the parent's shell, and dropping a read is the safe side either way. Its functions do not carry
over: each call starts a new shell, only the directory kept. A refused call ran nothing:
it moves no shell, and its reads stay, ``denied``, after a move too (a relative one then has no
``path``: which file it named is not known; ``guidance_read``, reach and skill use skip a denied read). The reads are settled when the trace ends,
since a ``permission_denials`` entry comes only in the final result.

Token counts cover the same scope as ``cost_usd``: summed over ``modelUsage``
(parent, subagents and helper models) when the result has it, else the parent's
``usage``; ``usage_scope`` says which (``tree`` or ``main``).
"""

from __future__ import annotations

from collections import Counter
import json
import re
from dataclasses import dataclass, field
from collections.abc import Iterable
from datetime import datetime
from pathlib import PureWindowsPath
from typing import Any

from dokimi.context.trace import parse_trace
from dokimi.digest import digest_text
from dokimi.measure import is_finite

from .cli_traces import _failed_read, codex_json, copilot_json, failed_search, shell_walked
from .shell_walk import standalone_command
from .turn_events import claude_events, usage_remainder
from .transcript import Transcript, _from_cwd, _parse_time, clip_output, relative_path, shown_read

TRACE_FORMATS = ("claude-stream-json", "codex-json", "copilot-json", "text")

_GREP_TOOL = "Grep"  # Claude Code's search tool: with ``output_mode`` ``content`` it prints the lines it finds
_NO_GREP_LINES = ("", "No matches found")  # what a Grep result says when it prints no line
_SHELL_TOOL = "Bash"  # a POSIX shell: its command is parsed for the files it prints (not PowerShell's)
_COMMAND_TOOLS = {_SHELL_TOOL, "PowerShell"}
_READ_TOOLS = {"Read"}
_EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
_AGENT_TOOLS = {"Agent", "Task"}
_MCP_TOOL_PREFIX = "mcp__"
_HOOK_DENIAL = re.compile(r"\s*PreToolUse:[\w.-]+ hook error")


def convert(fmt: str, raw: str, workdir: str | None = None, cwd: str = "") -> Transcript:
    """Convert a raw harness stdout in format ``fmt`` to a :class:`Transcript`.

    ``cwd`` is the directory the harness started in, relative to ``workdir``: a shell command's relative
    paths are read from there (in Claude Code, the first ``Bash`` call starts there)."""
    if fmt == "text":
        return Transcript(answer=raw.strip())
    if fmt == "claude-stream-json":
        return _claude_stream_json(raw, workdir, cwd)
    if fmt in ("codex-json", "copilot-json"):
        return (codex_json if fmt == "codex-json" else copilot_json)(raw, workdir, cwd)
    raise ValueError(f"unknown trace format {fmt!r} (known: {', '.join(TRACE_FORMATS)})")


@dataclass
class _BashCall:
    """A Bash call, walked and settled when the trace ends: what came back for it decides its reads."""

    text: str
    event: dict[str, Any]  # its command event
    background: bool = False  # the tool result acknowledges launch instead of waiting for completion
    named: list[str] = field(default_factory=list)  # the files its command prints, from the start directory
    reads: list[dict[str, Any]] = field(default_factory=list)  # their read events: ``before`` the command event, ``after`` it
    before: list[dict[str, Any]] = field(default_factory=list)  # the reads named before its first glob operand (all, without one)
    after: list[dict[str, Any]] = field(default_factory=list)  # the reads named after it
    moves: bool = False  # the command may leave its shell in another directory
    unknown: int = 0  # the relative files it named after a directory change it could not follow, in itself
    searched: list[tuple[str, str]] = field(default_factory=list)  # the files its searches show lines of: as named, relative
    globbed: list[tuple[str, str]] = field(default_factory=list)  # its printers' glob operands: as named, relative
    result: str | None = None  # "ok", "error" or "denied"; None while nothing came back
    silent: bool = False  # the result came back with no text: no search of it showed a line


@dataclass
class _Stream:
    """What a Claude stream-json trace carries from line to line."""

    workdir: str | None
    cwd: str  # where the Bash shell starts, relative to workdir
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool_use id -> its event
    bash: dict[int, _BashCall] = field(default_factory=dict)  # id() of a Bash call's command event -> the call
    stop_at: dict[str, int] = field(default_factory=dict)  # message id -> its index in ``stop_reasons``
    relative_greps: set[int] = field(default_factory=set)  # id() of a Grep call's event that searched a relative path


def _claude_stream_json(raw: str, workdir: str | None, cwd: str = "") -> Transcript:
    out = Transcript()
    start: datetime | None = None
    stream = _Stream(workdir, cwd)
    for n, line in enumerate(raw.split("\n"), 1):  # not splitlines: a JSON string may hold U+2028 or U+0085
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:  # not JSON, or a number past the digit limit
            out.dropped_lines += 1
            out.errors.append(f"line {n}: not JSON")
            continue
        if not isinstance(rec, dict):
            out.dropped_lines += 1
            out.errors.append(f"line {n}: not a JSON object")
            continue
        t = None
        stamp = _parse_time(rec.get("timestamp"))
        if stamp is not None:
            start = start or stamp
            t = round((stamp - start).total_seconds(), 3)
        try:
            _apply(out, rec, t, stream)
        except (AttributeError, TypeError) as exc:  # valid JSON of an unexpected shape
            out.dropped_lines += 1
            out.errors.append(f"line {n}: unexpected shape ({exc})")
    out.completed_read_paths.update(e["path"] for e in out.events if shown_read(e) and e.get("rc") == 0 and e.get("path"))
    _walk_bash(out, stream)
    _settle_bash(out, stream.bash.values())
    _settle_grep(out, stream)
    trace = parse_trace(raw)
    main = trace.main_calls()  # the first call, measured or not: the baseline is never a later prompt
    out.first_prompt_tokens = main[0]["prompt_tokens"] if main else None
    out.events.extend(claude_events(trace, start))
    if out.usage_scope:  # the result's totals, closed against the turns of the same scope
        from dokimi.harnesses.claude_json import reported_counts
        reported = reported_counts(out.final_record or {})
        out.output_tokens_complete = "output" in reported
        totals = {"input": out.input_tokens, "output": out.output_tokens,
                  "cache_read": out.cache_read_tokens, "cache_write": out.cache_write_tokens}
        totals = {field: total if field in reported else None for field, total in totals.items()}  # an omitted total is unknown
        out.events.append(usage_remainder(out.events, totals, tree=out.usage_scope == "tree"))
    return out


def _apply_result(out: Transcript, block: dict[str, Any], stream: _Stream) -> None:
    """Attach one tool_result to the event of its tool_use."""
    tool_id = block.get("tool_use_id", "")
    result_of = stream.by_id.get(tool_id)
    if result_of is None:
        return
    output = _result_text(block.get("content"))
    # A PreToolUse hook that refuses the call (exit 2) comes back as an error result
    # naming the hook; the command never ran, so it has no rc.
    denied = bool(block.get("is_error")) and bool(_HOOK_DENIAL.match(output or ""))
    call = stream.bash.get(id(result_of))
    if denied:
        _deny(stream, tool_id)
    elif call is not None:
        call.result = "error" if block.get("is_error") else "ok"
        call.silent = output == ""
    _record_result(result_of, output, bool(block.get("is_error")), denied)
    if result_of["kind"] == "command" and (call is None or not call.background):
        out.command_results.append(result_of)


def _record_result(event: dict[str, Any], output: str | None, failed: bool, denied: bool) -> None:
    kind, name = event["kind"], event.get("name", "")
    if not denied and (kind in {"read", "edit", "command"} or name == "Skill" or name.startswith(_MCP_TOOL_PREFIX)):
        event["rc"] = int(failed)
    # mutation-ok[drop-clause]: Only Grep can have searched before Bash events are settled.
    if name == _GREP_TOOL and (failed or (output or "").strip() in _NO_GREP_LINES):
        event.pop("searched", None)
    if kind == "command" and output is not None:
        event["output"], event["output_truncated"] = clip_output(output)


def _set_num_turns(out: Transcript, turns: Any) -> None:
    out.num_turns = turns if isinstance(turns, int) and not isinstance(turns, bool) else None
    if out.num_turns is None and turns is not None:
        out.errors.append(f"result num_turns {str(turns)[:50]!r} is not an integer; recorded as null")


def _set_cost(out: Transcript, cost: Any) -> None:
    """A cost that is not a finite number of 0 or more is unknown: the batch charges the cell its cap for it."""
    out.cost_usd = cost if is_finite(cost) and cost >= 0 else None
    if out.cost_usd is None and cost is not None:
        out.errors.append(f"result total_cost_usd {str(cost)[:50]!r} is not a finite number of 0 or more; recorded as null")


def _deny(stream: _Stream, tool_id: Any) -> None:
    """A refused call (a hook's result or a final ``permission_denials`` entry): it never ran."""
    event = stream.by_id[tool_id]
    event["denied"] = True
    event.pop("searched", None)  # a refused Grep call showed no line
    if event.get("name", "").startswith(_MCP_TOOL_PREFIX):
        event.pop("rc", None)
    if id(event) in stream.bash:
        stream.bash[id(event)].result = "denied"


def _walk_bash(out: Transcript, stream: _Stream) -> None:
    """Each Bash call's command walked (:func:`~dokimi.repos.shell_walk.shell_walk`), once every result and denial
    is in, in the trace's order, and a read event put before its command event for each file it names (:func:`_with_reads`). Each call is
    walked alone: Claude Code starts it in a new shell, which keeps the directory but no function an earlier call
    defined (``cat() { echo hi; }``, then ``cat AGENTS.md``, reads the file)."""
    for call in stream.bash.values():
        walked = shell_walked(call.text, stream.cwd)
        call.named, call.moves, call.unknown = walked.reads, walked.moved, walked.unknown
        call.reads = [_read(call.event, p, stream.workdir) for p in call.named]
        call.searched = [(p, relative_path(p, stream.workdir)) for p in walked.searched]
        call.globbed = [(p, relative_path(p, stream.workdir)) for p in walked.globbed]
        call.before, call.after = walked.split(call.reads)
    if stream.bash:
        out.events[:] = [e for event in out.events for e in _with_reads(event, stream.bash.get(id(event)))]


def _with_reads(event: dict[str, Any], call: _BashCall | None) -> list[dict[str, Any]]:
    """A Bash call's command event between its read events: those its command names before its first glob operand come
    before it, the others after it, so that ``skills_used`` finds a glob and a read in the order the command shows them."""
    return [event] if call is None else [*call.before, event, *call.after]


def _read(event: dict[str, Any], path: str, workdir: str | None) -> dict[str, Any]:
    """The read event of a file a Bash call's command prints, at the call's time and in its agent."""
    read = {"t": event["t"], "kind": "read", "path": relative_path(path, workdir)}
    if "agent" in event:
        read["agent"] = event["agent"]
    return read


def _settle_bash(out: Transcript, calls: Iterable[_BashCall]) -> None:
    """Each Bash call's reads, once every result and denial is in. In the trace's order:

    - a denied call ran nothing: it moves no shell, and its reads stay, ``denied``, after a move too (a relative
      one then with no ``path``);
    - a call that failed and was one read naming one file (``cat AGENTS.md`` of a missing file, after any
      ``cd``: :func:`~dokimi.repos.cli_traces._failed_read`) drops its reads;
    - after a call that was not denied and may have moved its shell, only absolute reads are known, in
      every agent: a subagent may share the parent's shell;
    - else the reads get ``rc`` 0, since a failure does not say which file failed (``cat a missing``). A successful,
      dedicated foreground call's reads are recorded as confirmed for strict scoring.

    ``out.unknown_reads`` counts the relative reads of the calls neither denied nor failed as above whose directory
    was not known: dropped after a move, or after a directory change in the call that the walker could not follow
    (``cd -; cat a``).
    """
    moved = False  # the shell may have left its start directory
    dropped: set[int] = set()
    for call in calls:
        failed = call.result == "error" and _failed_read(call.text, 1, exit_known=False)
        confirmed = bool(call.reads) and call.result == "ok" and not call.background and standalone_command(call.text)
        if call.result != "denied":
            out.unknown_reads += 0 if failed else call.unknown
            _note_searched(call, moved)  # it drops a failed one-file search itself, but keeps a failed pipeline's
            _note_globbed(call, moved)
        for read, path in zip(call.reads, call.named, strict=True):
            unknown = moved and not path.startswith("/")  # the shell's directory is not known, nor the file
            if call.result == "denied":  # kept after a move too, with no path when it was relative
                _deny_read(read, unknown)
            elif failed or unknown:
                dropped.add(id(read))
                out.unknown_reads += not failed  # dropped as its directory was not known, not as it failed
            elif call.result:
                read["rc"] = 0
                if confirmed:
                    out.completed_read_paths.add(read["path"])
        moved |= call.moves and call.result != "denied"
    if dropped:
        out.events[:] = [e for e in out.events if id(e) not in dropped]


def _settle_grep(out: Transcript, stream: _Stream) -> None:
    """A ``Grep`` call's relative path starts at the directory of Claude Code's shell, which a Bash call before it that was not
    denied may have moved (as for a Bash search in :func:`_note_searched`): the file it searched is not known, so it has no ``searched``."""
    moved = False
    for event in out.events:
        if id(event) in stream.relative_greps and moved:
            event.pop("searched", None)
        if (call := stream.bash.get(id(event))) is not None:
            moved |= call.moves and call.result != "denied"


def _note_searched(call: _BashCall, moved: bool) -> None:
    """Put the files the call's searches show lines of on its command event: not a relative one after the shell moved
    (its directory is not known; ``unknown_reads`` counts reads only), and none for a call refused or failed as one search of one file, or whose result has no text."""
    no_match = call.result == "error" and failed_search(call.text, 1, exit_known=False)  # Claude Code reports no exit code: any error is a no match
    kept = [] if call.silent or no_match else [rel for raw, rel in call.searched if not (moved and not raw.startswith("/"))]
    if kept:
        call.event["searched"] = kept


def _note_globbed(call: _BashCall, moved: bool) -> None:
    """Put the glob operands of the call's printers on its command event: not a relative one after the shell moved. A failed call
    keeps them, as its error does not say that no file was shown (:func:`~dokimi.repos.cli_traces.failed_glob`)."""
    kept = [rel for raw, rel in call.globbed if not (moved and not raw.startswith("/"))]
    if kept:
        call.event["globbed"] = kept


def _deny_read(read: dict[str, Any], unknown: bool) -> None:
    """A refused call's read; ``unknown``: relative, after a move, so the file it named is not known and has no path."""
    read["denied"] = True
    if unknown:
        del read["path"]


def _added_text(args: Any) -> str:
    """The text an edit tool adds: the new side of each replacement, or the whole file of a write (choices.py)."""
    if not isinstance(args, dict):
        return ""
    if isinstance(args.get("edits"), list):  # MultiEdit
        return "\n".join(_added_text(edit) for edit in args["edits"] if isinstance(edit, dict))
    if isinstance(args.get("new_string"), str):
        old = Counter(str(args.get("old_string", "")).splitlines())
        added = []
        for line in args["new_string"].splitlines():
            if old[line]:
                old[line] -= 1
            else:
                added.append(line)
        return "\n".join(added)
    return str(args.get("content") or args.get("new_source") or "")


def _absolute(path: str) -> bool:
    """Whether a tool's ``path`` is absolute as :func:`~dokimi.repos.transcript._from_cwd` reads it: POSIX or Windows
    (``C:/ws/f``, ``C:\\ws\\f``, ``\\\\host\\share\\f``), a shell's ``cd`` does not change what it names."""
    return path.startswith("/") or PureWindowsPath(path).is_absolute()


def _tool_use(out: Transcript, block: dict[str, Any], t: float | None, agent: str, stream: _Stream) -> None:
    """The event of one tool_use block; a Bash call's derived reads come before it when the trace ends (:func:`_walk_bash`)."""
    event = _tool_event(block, t, stream.workdir, stream.cwd)
    if agent:
        event["agent"] = agent
    if block.get("name") == _SHELL_TOOL:
        args = block.get("input")
        background = isinstance(args, dict) and args.get("run_in_background") is True
        stream.bash[id(event)] = _BashCall(str(event["text"]), event, background=background)
    elif event.get("searched") and not _absolute(str(block["input"].get("path"))):
        stream.relative_greps.add(id(event))
    if block.get("name") in _AGENT_TOOLS:
        out.subagent_calls = (out.subagent_calls or 0) + 1
    if block.get("name") in _EDIT_TOOLS:
        out.added_text.append((event, _added_text(block.get("input"))))
    out.events.append(event)
    if block.get("id"):
        stream.by_id[block["id"]] = event


def _apply(out: Transcript, rec: dict[str, Any], t: float | None, stream: _Stream) -> None:
    kind = rec.get("type")
    if kind == "system" and rec.get("subtype") == "init":
        _apply_init(out, rec)
    elif kind == "assistant":
        _apply_assistant(out, rec, t, stream)
    elif kind == "user":
        for block in _content(rec, out):
            if block.get("type") == "tool_result":
                # a result that names no recorded call is lost: a dropped line
                if not _well_formed_tool_result(block):
                    _drop(out, "a tool_result with no usable tool_use_id")
                elif block["tool_use_id"] not in stream.by_id:
                    _drop(out, "a tool_result for no recorded tool call")
                else:
                    _apply_result(out, block, stream)
    elif kind == "result":
        _apply_final(out, rec, stream)


def _apply_init(out: Transcript, rec: dict[str, Any]) -> None:
    out.start_record = rec
    out.harness_version = rec.get("claude_code_version")
    out.init_model = str(rec["model"]) if rec.get("model") else None
    # Claude Code loads AGENTS.md through a built-in plugin (cc-plugin-agents-md) on some versions
    out.plugins = sorted(str(p.get("name")) for p in rec.get("plugins") or []
                         if isinstance(p, dict) and p.get("name"))


def _apply_assistant(out: Transcript, rec: dict[str, Any], t: float | None, stream: _Stream) -> None:
    for block in _content(rec, out):
        if block.get("type") == "tool_use":
            if not _well_formed_tool_use(block):  # an unreadable call is a dropped line, not an empty one
                _drop(out, "a tool_use with no usable id, name or input")
                continue
            _tool_use(out, block, t, str(rec.get("parent_tool_use_id") or ""), stream)
    model = (rec.get("message") or {}).get("model")
    # A subagent's model is its definition's, not the run's; "<synthetic>" marks a reply Claude Code wrote itself.
    if model and model != "<synthetic>" and rec.get("parent_tool_use_id") is None:
        out.answered_by.add(str(model))
    stop = (rec.get("message") or {}).get("stop_reason")
    if isinstance(stop, str) and rec.get("parent_tool_use_id") is None:
        mid = (rec.get("message") or {}).get("id")
        if isinstance(mid, str) and mid in stream.stop_at:  # one reply split over records: the last one counts
            out.stop_reasons[stream.stop_at[mid]] = stop
        else:
            if isinstance(mid, str) and mid:
                stream.stop_at[mid] = len(out.stop_reasons)
            out.stop_reasons.append(stop)


def _apply_final(out: Transcript, rec: dict[str, Any], stream: _Stream) -> None:
    out.final_record = rec
    out.answer = str(rec.get("result") or "").strip()
    _set_cost(out, rec.get("total_cost_usd"))
    out.result_seen = True
    _set_num_turns(out, rec.get("num_turns"))
    out.is_error = bool(rec.get("is_error"))
    out.result_subtype = rec.get("subtype")
    out.subagent_calls = out.subagent_calls or 0
    if not isinstance(rec.get("usage") or {}, dict):
        raise TypeError("usage is not an object")
    from dokimi.harnesses.claude_json import token_counts
    counts = token_counts(rec)
    if counts is not None:
        out.usage_scope, (out.input_tokens, out.output_tokens, out.cache_read_tokens,
                          out.cache_write_tokens) = counts
    for denial in rec.get("permission_denials") or []:
        if isinstance(denial, dict) and denial.get("tool_use_id") in stream.by_id:
            _deny(stream, denial["tool_use_id"])


def _well_formed_tool_use(block: dict[str, Any]) -> bool:
    """A tool call names itself, has an id its result can find, and has an object of input."""
    return (isinstance(block.get("id"), str) and bool(block["id"])
            and isinstance(block.get("name"), str) and bool(block["name"])
            and isinstance(block.get("input"), dict))


def _well_formed_tool_result(block: dict[str, Any]) -> bool:
    """A tool result names the call it answers by a non-empty string id."""
    return isinstance(block.get("tool_use_id"), str) and bool(block["tool_use_id"])


def _tool_event(block: dict[str, Any], t: float | None, workdir: str | None, cwd: str = "") -> dict[str, Any]:
    name = str(block.get("name") or "")
    raw_args = block.get("input")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    event: dict[str, Any] = {"t": t}
    if name in _COMMAND_TOOLS:
        event.update(kind="command", text=str(args.get("command", "")), rc=None)
    elif name in _READ_TOOLS | _EDIT_TOOLS:
        path = args.get("file_path") or args.get("notebook_path") or ""
        event.update(kind="read" if name in _READ_TOOLS else "edit", path=relative_path(str(path), workdir))
    else:
        event.update(kind="tool", name=name)
        if name == "Skill":  # Claude Code names the skill in `skill`; older versions in `command`
            event["skill"] = str(args.get("skill") or args.get("command") or "")
        if name.startswith(_MCP_TOOL_PREFIX):
            event["mcp_arguments_sha256"] = digest_text(json.dumps(args, sort_keys=True, separators=(",", ":")))
        if name == _GREP_TOOL and args.get("output_mode") == "content" and args.get("path"):
            # the default mode prints names only; a relative path starts at the directory the harness started in
            event["searched"] = [relative_path(_from_cwd(str(args["path"]), cwd), workdir)]
    return event


def _result_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(parts) if parts else None
    return None


def _content(rec: dict[str, Any], out: Transcript) -> list[dict[str, Any]]:
    """The object blocks of a message; a record with a block or a content of another shape counts as dropped."""
    content = (rec.get("message") or {}).get("content")
    if rec.get("type") == "user" and (isinstance(content, str) or content is None):  # a user's prompt is a plain string: nothing lost
        return []
    if not isinstance(content, list):
        _drop(out, "a message whose content is not a list")
        return []
    blocks = [b for b in content if isinstance(b, dict) and isinstance(b.get("type"), str)]  # a block says its type
    if len(blocks) != len(content):
        _drop(out, "a content block with no string type")
    return blocks


def _drop(out: Transcript, why: str) -> None:
    """Count one unreadable part of the trace as dropped, and say why in the cell's trace errors."""
    out.dropped_lines += 1
    out.errors.append(why)
