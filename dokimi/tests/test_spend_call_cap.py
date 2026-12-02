# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--max-calls``: a spend cap that needs no price, for a provider that reports none (a CLI login), and a
``--max-usd`` that says up front it cannot be enforced there instead of stopping after one call."""

from __future__ import annotations

import argparse
import json
import threading

import pytest

from dokimi import cli, llm_pricing
from dokimi.commands import skill_coverage as cmd
from dokimi.commands.novelty_routing_report import partial_exit_code
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost
from dokimi.novelty.client import LLMClient, NestedSpendCap
from dokimi.novelty.cost import usd_cap_refusal
from dokimi.spend import SpendCap, SpendCapReached
from dokimi.utils import InputError

UNPRICED = UsageRecord(prompt_tokens=10, completion_tokens=2, total_tokens=12, cost_usd=None)
REPLAYED = UsageRecord(prompt_tokens=10, completion_tokens=2, total_tokens=12, cost_usd=0.01, replayed=True)


def _client(cap: SpendCap, usage=UNPRICED, provider: str = "claude-cli") -> tuple[LLMClient, list[str]]:
    seen: list[str] = []

    def transport(prompt, system):
        seen.append(prompt)
        return "ok", usage

    return LLMClient(model="sonnet", provider=provider, role="r", transport=transport, cap=cap), seen


def test_max_calls_stops_an_unpriced_run_at_n_calls():
    client, seen = _client(SpendCap(None, max_calls=3))
    for n in range(3):
        assert client.text(f"q{n}") == "ok"  # no price: no stop, as long as no --max-usd is set
    with pytest.raises(SpendCapReached) as stop:
        client.text("q3")
    assert stop.value.reason == "call_cap"
    assert "3 of 3 calls" in str(stop.value) and "--max-calls" in str(stop.value)
    assert seen == ["q0", "q1", "q2"]  # the fourth call was never made


def test_a_replayed_reply_gives_its_slot_back():
    cap = SpendCap(None, max_calls=1)
    client, seen = _client(cap, usage=REPLAYED)
    for n in range(4):
        client.text(f"q{n}")
    assert len(seen) == 4 and cap.started_calls == 0


def test_calls_in_flight_cannot_overshoot_the_call_cap():
    cap = SpendCap(None, max_calls=5)
    passed: list[int] = []
    barrier = threading.Barrier(20)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            cap.before_call("m")
        except SpendCapReached:
            return
        passed.append(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(passed) == 5


def test_a_child_cap_frees_its_slot_when_the_parent_refuses():
    parent = SpendCap(None, max_calls=1)
    child = NestedSpendCap(None, parent=parent)
    child.max_calls = 5
    child.before_call("m")
    with pytest.raises(SpendCapReached):
        child.before_call("m")
    assert child.started_calls == 1


def test_max_usd_still_stops_on_an_unpriced_api_call_and_names_max_calls():
    client, _ = _client(SpendCap(1.0), provider="openai")
    with pytest.raises(SpendCapReached) as stop:
        client.text("q")
    assert stop.value.reason == "no_price" and "--max-calls" in str(stop.value)


@pytest.mark.parametrize("provider, refused", [("claude-cli", True), ("codex-cli", True), ("openai", False)])
def test_max_usd_on_a_cli_provider_is_refused_before_any_call(provider, refused):
    message = usd_cap_refusal(1.0, [provider])
    assert (message is not None) == refused
    if refused:
        assert f"--max-usd 1 cannot be enforced on {provider}" in message and "--max-calls N" in message
    assert usd_cap_refusal(None, [provider]) is None


def test_the_novelty_cap_refuses_max_usd_on_a_cli_role_and_builds_a_call_only_cap():
    with pytest.raises(InputError, match="cannot be enforced on claude-cli"):
        cost.spend_cap(argparse.Namespace(max_usd=1.0, max_calls=None), "claude-cli")
    args = argparse.Namespace(max_usd=None, max_calls=4)
    cap = cost.spend_cap(args, "claude-cli")
    assert cap.max_calls == 4 and cap.limit_usd is None
    assert cost.spend_cap(args, "openai") is cap  # one cap for every role
    assert cost.spend_cap(argparse.Namespace(max_usd=None, max_calls=None), "claude-cli") is None


def test_a_call_cap_stop_is_a_budget_stop():
    assert partial_exit_code("call_cap") == 3


def _skill_inputs(tmp_path):
    skill = tmp_path / "demo" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("# Skill\nUse the -x flag.\n", encoding="utf-8")
    evals = tmp_path / "evals.json"
    evals.write_text(json.dumps({"evals": [{"id": "e1", "prompt": "what flag?", "expected_output": "-x"}]}),
                     encoding="utf-8")
    return skill, evals


def _main(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_skill_coverage_refuses_max_usd_on_claude_cli_before_the_first_call(tmp_path, monkeypatch, capsys):
    skill, evals = _skill_inputs(tmp_path)
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *a: 0.001)  # a list price exists for the model
    monkeypatch.setattr(cmd, "_client", lambda args: pytest.fail("a client was built"))
    code = _main(monkeypatch, "eval", "skill-coverage", str(skill), str(evals),
                 "--model", "claude-cli/sonnet", "--max-usd", "1")
    assert code == 3
    err = capsys.readouterr().err
    assert "cannot be enforced on claude-cli" in err and "--max-calls" in err and "no call was made" in err


def test_skill_coverage_max_calls_caps_a_cli_run(tmp_path, monkeypatch, capsys):
    skill, evals = _skill_inputs(tmp_path)
    made: list[str] = []
    real = cmd._client

    def fake_client(args):
        client = real(args)

        def transport(prompt, system):
            made.append(prompt)
            return json.dumps({"requirements": [{"section": "must_hold", "text": "Use the -x flag."}]}), UNPRICED

        client.transport = transport
        return client

    monkeypatch.setattr(cmd, "_client", fake_client)
    code = _main(monkeypatch, "eval", "skill-coverage", str(skill), str(evals),
                 "--model", "claude-cli/sonnet", "--max-calls", "1")
    assert code == 1
    assert len(made) == 1  # the second (mapping) call was refused
    assert "call cap reached: 1 of 1 calls" in capsys.readouterr().err
