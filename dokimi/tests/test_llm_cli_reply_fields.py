# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``claude-cli`` reply whose ``usage``, ``total_cost_usd`` or ``modelUsage`` is not what the CLI documents."""

from __future__ import annotations

import json

import pytest

from dokimi import llm_cli
from dokimi.process import FakeRunner, reply


def _ok(**over) -> str:
    payload = {"type": "result", "is_error": False, "result": "PONG", "stop_reason": "end_turn",
               "total_cost_usd": 0.005, "usage": {"input_tokens": 2, "output_tokens": 3},
               "modelUsage": {"claude-sonnet-5-5": {"outputTokens": 3}}}
    payload.update(over)
    return json.dumps(payload)


@pytest.fixture
def answers(monkeypatch, tmp_path):
    """Every CLI call answers from this list, consumed in order."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(llm_cli, "cli_version", lambda provider: "2.1.303 (Claude Code)")
    queue: list = []
    monkeypatch.setattr(llm_cli.process, "run", FakeRunner(lambda call: queue.pop(0)))
    return queue


@pytest.mark.parametrize("bad", [
    pytest.param("n/a", id="text"), pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"), pytest.param(-5, id="negative"), pytest.param([3], id="list"),
    pytest.param(True, id="true"), pytest.param(3.5, id="fraction"), pytest.param(None, id="null"),
])
def test_a_token_count_that_does_not_parse_counts_as_0_and_the_reply_is_kept(answers, bad):
    answers.append(reply(_ok(usage={"input_tokens": bad, "cache_creation_input_tokens": bad,
                                           "cache_read_input_tokens": bad, "output_tokens": bad})))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG"
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.cache_read_tokens) == (0, 0, 0)
    assert (out.usage.cache_write_tokens, out.usage.total_tokens) == (0, 0)


def test_a_token_count_that_is_a_whole_number_in_float_form_is_kept(answers):
    answers.append(reply(_ok(usage={"input_tokens": 2.0, "output_tokens": 3.0})))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.total_tokens) == (2, 3, 5)


def test_a_usage_that_is_not_an_object_gives_no_tokens(answers):
    answers.append(reply(_ok(usage=[2, 3])))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG" and (out.usage.prompt_tokens, out.usage.completion_tokens) == (0, 0)


@pytest.mark.parametrize("bad", [
    pytest.param(True, id="true"), pytest.param(float("nan"), id="nan"), pytest.param(float("inf"), id="inf"),
    pytest.param(-0.5, id="negative"), pytest.param("0.5", id="string"),
])
def test_a_list_cost_that_is_not_a_finite_number_of_0_or_more_is_unknown(answers, bad):
    answers.append(reply(_ok(total_cost_usd=bad)))
    assert llm_cli.call("claude-cli", model="sonnet", prompt="p").list_cost_usd is None


def test_a_list_cost_of_0_is_kept(answers):
    answers.append(reply(_ok(total_cost_usd=0)))
    assert llm_cli.call("claude-cli", model="sonnet", prompt="p").list_cost_usd == 0.0


def test_a_model_usage_that_is_not_an_object_names_no_model(answers):
    answers.append(reply(_ok(modelUsage=["claude-haiku-5-5"])))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG" and out.model_id is None
