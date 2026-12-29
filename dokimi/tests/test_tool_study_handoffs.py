# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check the raw stream joins documented in docs/tool-study.md, Claude Code handoffs."""

import json

import pytest

from dokimi.files import InputError
from dokimi.tool_study.handoffs import handoffs, read_handoffs
from tool_study_cli import invoke


def _request(call="private-call", name="Agent", agent="private-agent"):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": name, "id": call,
         "input": {"subagent_type": agent, "prompt": "private-prompt"}}]}}


def _result(**details):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "private-call", "content": "private text"}]},
        "tool_use_result": {"agentId": "private-task", **details}}


START = {"type": "system", "subtype": "task_started", "task_id": "private-task", "tool_use_id": "private-call"}
DONE = {**START, "subtype": "task_notification", "status": "completed", "summary": "private-output"}
ACK = _result(status="async_launched", isAsync=True, outputFile="private-file")
NAMED = _result(status="completed", agentType="private-agent")


def test_cli_redacts_and_deduplicates_out_of_order_events(tmp_path, capsys):
    path = tmp_path / "stream.jsonl"
    events = [DONE, _request(), START, ACK, DONE, _request(), ACK, START, {"type": "result", "subtype": "success"}]
    path.write_text("\n\n".join(map(json.dumps, events)), encoding="utf-8")
    doc = invoke(capsys, "handoffs", "--trace", path)
    assert "private" not in json.dumps(doc)
    result = doc["data"]
    assert result["root"] == {"requested": 1, "completed": 1, "async_launched": 1,
                              "async_completed": 1, "failed": 0, "unknown": 0}
    assert result["calls"] == [{"parent": None, "call": 0, "task": 0, "status": "completed",
                                 "started": True, "async_launched": True, "notification_completion": True,
                                 "named_completion": False, "conflict": False, "name_matches": None}]
    assert result["nested"]["requested"] == result["missing_ids"] == 0


def test_launch_alone_and_result_success_are_inconclusive():
    result = handoffs([_request(), START, ACK, {"type": "result", "subtype": "success"}])
    assert result["root"]["async_launched"] == result["root"]["unknown"] == 1
    assert result["root"]["async_completed"] == result["root"]["completed"] == 0


@pytest.mark.parametrize("status", ["failed", "stopped", "canceled", "cancelled", "error"])
def test_failure_and_conflicting_notifications(status):
    events = [_request(), START, ACK, dict(DONE, status=status)]
    assert handoffs(events)["root"]["failed"] == 1
    conflict = handoffs([*events, DONE])
    assert conflict["calls"][0]["conflict"]
    assert conflict["root"]["unknown"] == 1
    assert conflict["root"]["completed"] == conflict["root"]["async_completed"] == 0


@pytest.mark.parametrize("suffix", [
    [DONE], [START], [START, dict(DONE, task_id="other")], [START, dict(DONE, tool_use_id="other")],
    [START, dict(DONE, status="running")], [START, dict(DONE, parent_tool_use_id="nested")],
    [START, dict(DONE, task_id=None)], [START, dict(DONE, tool_use_id=None)],
    [START, DONE, dict(START, task_id="second")], [START, DONE, _result(agentId="other")],
    [START, DONE, _request(agent="other")], [NAMED, _result(status="completed", agentType="other")],
    [_result(status="completed")],
])
def test_unmatched_and_conflicting_evidence_is_unknown(suffix):
    result = handoffs([_request(), *suffix])
    assert result["root"]["unknown"] == 1
    assert result["root"]["completed"] == 0


def test_named_result_and_notification_count_once_without_ack():
    for suffix in ([NAMED], [START, DONE], [START, DONE, NAMED]):
        result = handoffs([_request(name="Task"), *suffix])
        assert result["root"]["completed"] == 1
        assert result["root"]["async_completed"] == result["root"]["async_launched"] == 0
        assert result["calls"][0]["named_completion"] == (NAMED in suffix)
    assert handoffs([_request(), NAMED])["calls"][0]["name_matches"] is True
    assert handoffs([_request(agent="other"), NAMED])["calls"][0]["name_matches"] is False


def test_nested_uses_its_own_parent_and_opaque_call_slots():
    nested = [dict(e, parent_tool_use_id="outer") for e in [_request(), START, ACK, DONE]]
    result = handoffs([_request("outer"), _request(), *nested])
    assert result["root"]["unknown"] == 2
    assert result["root"]["completed"] == 0
    assert result["nested"]["async_completed"] == 1
    outer, second, child = result["calls"]
    assert child["parent"] == outer["call"] == 0
    assert second["call"] == child["call"] == 1
    assert outer["task"] is None


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_nested_system_events_can_omit_parent(status):
    request = dict(_request(), parent_tool_use_id="outer")
    ack = dict(ACK, parent_tool_use_id="outer")
    result = handoffs([dict(DONE, status=status), _request("outer"), request, ack, START])
    assert result["root"]["unknown"] == 1
    assert result["nested"][status] == 1
    assert result["nested"]["async_completed"] == (status == "completed")
    outer, child = result["calls"]
    assert child["started"]
    assert child["parent"] == outer["call"]


def test_parentless_system_events_cannot_choose_between_repeated_call_ids():
    request = _request()
    child = dict(request, parent_tool_use_id="outer")
    result = handoffs([request, START, DONE, child])
    assert result["root"]["unknown"] == result["nested"]["unknown"] == 1
    assert not any(row["started"] for row in result["calls"])


def test_unrelated_or_unattributable_results():
    result = handoffs([_request(name="Bash"), START, ACK, DONE, _request(None), _request([])])
    assert result["root"]["requested"] == result["nested"]["requested"] == 0
    assert result["missing_ids"] == 2
    batch = _result(status="completed", agentType="private-agent")
    batch["message"]["content"].append({"type": "tool_result", "tool_use_id": "second"})
    assert handoffs([_request(), batch])["root"]["unknown"] == 1
    batch["message"]["content"][0]["is_error"] = True
    assert handoffs([_request(), batch])["root"]["failed"] == 1
    assert handoffs([_request(), _result(status="failed")])["root"]["failed"] == 1


@pytest.mark.parametrize("ack", [
    _result(status="async_launched"), _result(isAsync=True), _result(isAsync=True, status="async_launched", agentId=None),
])
def test_partial_acknowledgement_does_not_establish_async(ack):
    result = handoffs([_request(), ack, START, DONE])
    assert result["root"]["completed"] == 1
    assert result["root"]["async_launched"] == result["root"]["async_completed"] == 0


@pytest.mark.parametrize("raw", [
    "", "null", "[]", "{}", "not JSON", '{"type":"user","parent_tool_use_id":0}',
    '{"type":"result","session_id":"one"}\n{"type":"result","session_id":"two"}',
])
def test_invalid_or_mixed_stream(tmp_path, raw):
    path = tmp_path / "bad.jsonl"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(InputError, match="bad.jsonl"):
        read_handoffs(path)


def test_non_block_messages_and_nested_session():
    records = [{"type": "assistant", "message": {"content": "private"}}, {"type": "user", "message": []},
               {"type": "system", "session_id": "first"},
               {"type": "system", "session_id": "second", "parent_tool_use_id": "outer"}]
    assert handoffs(records)["calls"] == []


def test_partial_nested_stream_uses_parent_slot_and_ignores_non_requests():
    request = dict(_request(), parent_tool_use_id="outer")
    request["message"]["content"].extend([None, {"type": "text", "name": "Task", "id": "faux"}])
    result = handoffs([request, _request(" "), {"type": "system", "subtype": "init"}])
    assert result["missing_ids"] == 1
    assert result["nested"]["requested"] == 1
    assert result["calls"][0]["parent"] == 0
    assert result["calls"][0]["call"] == 1


def test_incomplete_and_ambiguous_specialist_identity():
    assert handoffs([_request(), _result(agentType="private-agent")])["root"]["unknown"] == 1
    for requests in ([_request(agent=None)], [_request(), _request(agent="other")]):
        assert handoffs([*requests, NAMED])["calls"][0]["name_matches"] is None
    other = dict(DONE, type="result")
    assert handoffs([_request(), START, other])["root"]["unknown"] == 1


def test_named_completion_without_notification_does_not_confirm_background_completion():
    result = handoffs([_request(), ACK, NAMED])
    assert result["root"]["completed"] == result["root"]["async_launched"] == 1
    assert result["root"]["async_completed"] == 0


def test_damaged_tail_reports_location_without_payload(tmp_path):
    path = tmp_path / "trace"
    path.write_text(json.dumps(_request()) + "\nprivate", encoding="utf-8")
    with pytest.raises(InputError, match="line 2") as exc:
        read_handoffs(path)
    assert "private" not in str(exc.value)
    with pytest.raises(InputError, match="event 1"):
        handoffs([{}])


def test_missing_call_id_cannot_bind_result(tmp_path):
    result = _result(status="completed", agentType="private-agent")
    result["message"]["content"][0].pop("tool_use_id")
    data = handoffs([_request(), result])
    assert data["missing_ids"] == data["root"]["unknown"] == 1
    with pytest.raises(InputError, match="missing.jsonl"):
        read_handoffs(tmp_path / "missing.jsonl")
