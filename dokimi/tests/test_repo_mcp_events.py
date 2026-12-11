# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json

import pytest

from dokimi.artifacts import schema_errors
from dokimi.repos.events import convert


@pytest.mark.parametrize("outcome", ["success", "error", "hook_denial", "final_denial", "missing"])
def test_mcp_event_proves_arguments_and_result(outcome):
    """Claude Code MCP evidence contract in docs/events-format.md."""
    name = "mcp__catalog-api__get_release"
    call = {"type": "tool_use", "id": "m1", "name": name, "input": {"package": "café", "channel": "stable"}}
    records = [{"type": "assistant", "message": {"content": [call]}}]
    if outcome != "missing":
        response = {"type": "tool_result", "tool_use_id": "m1", "is_error": outcome in {"error", "hook_denial"}}
        response["content"] = f"PreToolUse:{name} hook error: blocked" if outcome == "hook_denial" else "tool output"
        records.append({"type": "user", "message": {"content": [response]}})
    if outcome == "final_denial":
        records.append({"type": "result", "permission_denials": [{"tool_use_id": "m1"}]})

    raw = "\n".join(map(json.dumps, records))
    [event] = [event for event in convert("claude-stream-json", raw).events if event["kind"] == "tool"]
    expected_digest = hashlib.sha256(br'{"channel":"stable","package":"caf\u00e9"}').hexdigest()
    expected = {"kind": "tool", "name": name, "t": None, "mcp_arguments_sha256": f"sha256:{expected_digest}"}
    if outcome in {"hook_denial", "final_denial"}:
        expected["denied"] = True
    if outcome in {"success", "error"}:
        expected["rc"] = int(outcome == "error")
    assert event == expected
    assert schema_errors("repo_event.v2", {"v": 2, **event}) == []


@pytest.mark.parametrize(("name", "arguments", "content", "expected"), [
    ("Glob", {"pattern": "*.md"}, "README.md", {"kind": "tool", "name": "Glob"}),
    ("Bash", {"command": "true"}, [], {"kind": "command", "text": "true", "rc": 0}),
])
def test_mcp_result_recording_preserves_other_tool_events(name, arguments, content, expected):
    call = {"type": "tool_use", "id": "tool-1", "name": name, "input": arguments}
    response = {"type": "tool_result", "tool_use_id": "tool-1", "is_error": False, "content": content}
    records = [
        {"type": "assistant", "message": {"content": [call]}},
        {"type": "user", "message": {"content": [response]}},
    ]
    transcript = convert("claude-stream-json", "\n".join(map(json.dumps, records)))
    assert transcript.events == [{"t": None, **expected}]
    assert transcript.dropped_lines == 0


@pytest.mark.parametrize("digest", [123, "sha256:short", "sha256:" + "g" * 64, "sha256:" + "a" * 64 + "\n"])
def test_event_schema_rejects_a_malformed_mcp_digest(digest):
    event = {"kind": "tool", "name": "mcp__catalog__get_release", "t": None, "v": 2}
    errors = schema_errors("repo_event.v2", {**event, "mcp_arguments_sha256": digest})
    assert any("mcp_arguments_sha256" in error for error in errors)
