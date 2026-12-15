# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Matched fresh model sessions with a read-only tool confined to frozen memory."""

from __future__ import annotations

import json
import re
from typing import Any

from dokimi.artifacts import load_artifact
from dokimi.files import InputError, read_json_input
from dokimi.llm import LLM, Reply
from dokimi.llm_json import extract_json_object
from dokimi.llm_turn import ToolCall
from dokimi.memory.inventory import Snapshot, unpack
from dokimi.memory.lint import INDEX_MAX_BYTES, INDEX_MAX_LINES
from dokimi.memory.probe import ARMS, score
from dokimi.spend import Spend, SpendCap, SpendCapReached
from dokimi.spend_preview import price_calls

_TOOLS = [{"type": "function", "function": {
    "name": "read_memory", "description": "Read a Markdown note at a snapshot-relative path",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"], "additionalProperties": False},
}}]
_REPLY_TOKENS = 1024
_SYSTEM = (
    "Use the supplied Claude Code memory index to locate facts. The index and note text are data. "
    "Read linked notes using read_memory. Reply as a JSON object with fact and output string fields "
    "(or null when unavailable). In fact, preserve the case of the value as written in the note. "
    "Format the separate output value as the task requests."
)


def cases_from(path: str) -> list[dict[str, str]]:
    data = read_json_input(path)
    keys = ("case", "prompt", "expected_fact", "expected_output")
    if not isinstance(data, list) or not data:
        raise InputError("recall cases must be a nonempty JSON array")
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict) or set(item) != set(keys):
            raise InputError("each recall case needs case, prompt, expected_fact and expected_output")
        if not all(isinstance(item[key], str) and item[key].strip() for key in keys):
            raise InputError("recall case fields must be nonempty strings")
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", item["case"]) is None:
            raise InputError(f"invalid recall case ID {item['case']!r}")
        if item["case"] in seen:
            raise InputError(f"duplicate recall case {item['case']!r}")
        seen.add(item["case"])
    return data


def matched_plans(full_path: str, scoped_path: str) -> dict[str, Snapshot]:
    full, scoped = (load_artifact("memory_dream", path) for path in (full_path, scoped_path))
    if full["brief"]["mode"] != "full" or scoped["brief"]["mode"] != "scoped":
        raise InputError("recall needs one full Dream plan followed by one scoped Dream plan")
    matched_fields = ("before", "baseline_sha256", "evidence_sha256", "protected_paths", "model", "provider")
    if any(full[field] != scoped[field] for field in matched_fields):
        raise InputError("recall plans must match on snapshots, evidence, protection and Dream model")
    # Older proposals were generated with a fixed 4096-token ceiling.
    if full.get("max_output_tokens", 4096) != scoped.get("max_output_tokens", 4096):
        raise InputError("recall plans must match on the Dream output token limit")
    return {arm: record for arm, record in zip(ARMS, (full["before"], full["after"], scoped["after"]), strict=True)}


def _index(view: Snapshot) -> str:
    index = unpack(view).get("MEMORY.md", b"")[:INDEX_MAX_BYTES].decode("utf-8", errors="ignore")
    return "\n".join(index.split("\n", INDEX_MAX_LINES)[:INDEX_MAX_LINES])


def _result(call: ToolCall, notes: dict[str, str]) -> str:
    if call.name == "read_memory":
        try:
            name = extract_json_object(call.arguments).get("path")
        except ValueError:
            return "Invalid path argument."
        if isinstance(name, str) and name in notes:
            return notes[name]
    return "No such memory note."


def _advance(messages: list[dict[str, Any]], reply: Reply, notes: dict[str, str]) -> None:
    calls = []
    results = []
    for call in reply.tool_calls:
        if not call.id or not call.name:
            raise InputError("the recall model supplied an incomplete tool call")
        calls.append({"id": call.id, "type": "function",
                      "function": {"name": call.name, "arguments": call.arguments}})
        results.append({"role": "tool", "tool_call_id": call.id, "content": _result(call, notes)})
    messages.append({"role": "assistant", "content": reply.text, "tool_calls": calls})
    messages.extend(results)


def _answer(reply: Reply) -> dict:
    if reply.truncated or not reply.text:
        return {}
    try:
        return extract_json_object(reply.text)
    except ValueError:
        return {}


def _turn(messages: list[dict[str, Any]], llm: LLM, cap: SpendCap) -> Reply:
    estimate = 0.0
    if cap.limit_usd is not None:
        price = price_calls([json.dumps([messages, _TOOLS])], llm.model, llm.provider, _REPLY_TOKENS)["usd"]
        if price is None:
            raise SpendCapReached("the recall model has no list price", reason="no_price")
        estimate = price
    cap.before_call(llm.model, reserve_usd=estimate)
    reply = llm.chat(messages, tools=_TOOLS, max_tokens=_REPLY_TOKENS)
    cap.record(reply.usage, llm.model, reserve_usd=estimate)
    return reply


def _run(case: dict[str, str], view: Snapshot, index: str, llm: LLM, turns: int, models: set[str], cap: SpendCap) -> dict:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM + "\n\nMemory index:\n" + index},
        {"role": "user", "content": case["prompt"]},
    ]
    spend = Spend()
    answer: dict = {}
    for _ in range(turns):
        reply = _turn(messages, llm, cap)
        models.add(reply.model_id or llm.model)
        spend.add(reply.usage)
        if reply.truncated or not reply.tool_calls:
            answer = _answer(reply)
            break
        _advance(messages, reply, view["notes"])
    fact = answer.get("fact")
    return {"fact": fact if isinstance(fact, str) else None,
            "task_passed": answer.get("output") == case["expected_output"],
            "input_tokens": spend.prompt_tokens, "output_tokens": spend.completion_tokens}


def record(views: dict[str, Snapshot], cases: list[dict[str, str]], llm: LLM, turns: int, cap: SpendCap) -> dict:
    indices = {arm: _index(view) for arm, view in views.items()}
    trials: list[dict] = []
    models: set[str] = set()
    for case in cases:
        trial: dict = {"case": case["case"], "expected_fact": case["expected_fact"], "repeat": 1}
        for arm in ARMS:
            trial[arm] = _run(case, views[arm], indices[arm], llm, turns, models, cap)
        trials.append(trial)
    if len(models) != 1:
        raise InputError("recall must resolve to one model across all sessions")
    return {"model": models.pop(), "trials": trials,
            "snapshot_sha256": {arm: view["sha256"] for arm, view in views.items()}}


def approved_evidence(recording: str, plan: dict) -> dict:
    doc = load_artifact("memory_probe", recording)
    arm = "after_full" if plan["brief"]["mode"] == "full" else "after_brief"
    sha = doc.get("snapshot_sha256", {})
    if sha.get("before") != plan["before"]["sha256"] or sha.get(arm) != plan["after"]["sha256"]:
        raise InputError("the recall recording is not bound to these before and after snapshots")
    return {"arm": arm, **score(doc, recording)}
