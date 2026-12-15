# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The model a ``claude-cli`` reply names when ``modelUsage`` lacks the requested family: the one with most output."""

from __future__ import annotations

import json

import pytest

from dokimi import llm_cli
from dokimi.process import FakeRunner, reply

# An outputTokens that is not a finite number of 0 or more: it counts as 0, and the call still returns its reply.
_UNKNOWN_OUTPUTS = [
    pytest.param({"outputTokens": float("nan")}, id="nan"),
    pytest.param({"outputTokens": float("inf")}, id="inf"),
    pytest.param({"outputTokens": float("-inf")}, id="minus-inf"),
    pytest.param({"outputTokens": -50}, id="negative"),
    pytest.param({"outputTokens": "900"}, id="numeric-string"),
    pytest.param({"outputTokens": "n/a"}, id="text"),
    pytest.param({"outputTokens": True}, id="true"),
    pytest.param({"outputTokens": None}, id="null"),
    pytest.param({"costUSD": 0.1}, id="no-output"),
    pytest.param(["outputTokens", 900], id="not-a-dict"),
]


def _model_id(monkeypatch, tmp_path, model_usage: dict):
    """The model id :func:`llm_cli.call` reports for a reply carrying *model_usage*; the family asked for is not in it."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(llm_cli, "cli_version", lambda provider: "2.1.303 (Claude Code)")
    stdout = json.dumps({"type": "result", "is_error": False, "result": "PONG", "stop_reason": "end_turn",
                         "usage": {"input_tokens": 2, "output_tokens": 3}, "modelUsage": model_usage})
    monkeypatch.setattr(llm_cli.process, "run", FakeRunner(lambda call: reply(stdout)))
    out = llm_cli.call("claude-cli", model="claude-fable-5-1", prompt="ping")
    assert out.text == "PONG"
    return out.model_id


@pytest.mark.parametrize("helper", _UNKNOWN_OUTPUTS)
def test_an_unknown_output_count_never_outranks_the_model_with_most_output_in_either_key_order(
        monkeypatch, tmp_path, helper):
    assert _model_id(monkeypatch, tmp_path, {"helper": helper, "main": {"outputTokens": 5}}) == "main"
    assert _model_id(monkeypatch, tmp_path, {"main": {"outputTokens": 5}, "helper": helper}) == "main"


def test_a_fractional_output_count_below_one_outranks_a_zero(monkeypatch, tmp_path):
    assert _model_id(monkeypatch, tmp_path, {"first": {"outputTokens": 0}, "second": {"outputTokens": 0.5}}) == "second"


@pytest.mark.parametrize("first, second", [
    pytest.param({"outputTokens": -1}, {"outputTokens": None}, id="negative-then-null"),
    pytest.param({"outputTokens": None}, {"outputTokens": True}, id="null-then-true"),
])
def test_a_model_usage_whose_every_output_count_is_unknown_names_its_first_model(monkeypatch, tmp_path, first, second):
    # Each unknown count is 0, neither less nor more than another, so the tie keeps the first key.
    assert _model_id(monkeypatch, tmp_path, {"first": first, "second": second}) == "first"
