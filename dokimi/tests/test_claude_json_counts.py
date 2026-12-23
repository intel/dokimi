# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The token counts and ``num_turns`` of a ``claude -p`` result: only a finite number of 0 or more is a count."""

from __future__ import annotations

import json

import pytest

from dokimi.harnesses.claude_json import _parse_claude_json, reported_counts, solver_error

# json.dumps writes NaN and Infinity as the bare tokens json.loads accepts, as a result line can carry them.
_NOT_COUNTS = [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="minus-inf"),
    pytest.param(-5, id="negative"),
    pytest.param("7", id="numeric-string"),
    pytest.param("n/a", id="text"),
    pytest.param(True, id="true"),
    pytest.param(None, id="null"),
    pytest.param([7], id="list"),
]

_TREE = {"inputTokens": 10, "outputTokens": 4, "cacheReadInputTokens": 3, "cacheCreationInputTokens": 2}
_MAIN = {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}


def _record(**fields) -> str:
    return json.dumps({"type": "result", **fields})


def _usage(**fields):
    usage = _parse_claude_json(_record(**fields), "t", "m", 1.0)
    assert usage is not None
    return usage


@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_a_model_usage_count_that_is_not_a_count_is_0_and_not_reported(bad):
    obj = {"modelUsage": {"m": {**_TREE, "outputTokens": bad}}}
    usage = _usage(**obj)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (10, 0, 3, 2)
    assert usage.total_tokens == 10
    assert reported_counts(json.loads(_record(**obj))) == {"input", "cache_read", "cache_write"}


@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_a_usage_count_that_is_not_a_count_is_0_and_not_reported_when_there_is_no_model_usage(bad):
    obj = {"usage": {**_MAIN, "output_tokens": bad}}
    usage = _usage(**obj)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (10, 0, 3, 2)
    assert reported_counts(json.loads(_record(**obj))) == {"input", "cache_read", "cache_write"}


def test_a_bad_count_in_one_model_leaves_the_other_models_sum_and_drops_the_field():
    obj = {"modelUsage": {"a": _TREE, "b": {**_TREE, "inputTokens": -1}}}
    assert _usage(**obj).prompt_tokens == 10
    assert reported_counts(json.loads(_record(**obj))) == {"output", "cache_read", "cache_write"}


@pytest.mark.parametrize("value", [10, 10.0, 10.9])
def test_a_whole_or_fractional_number_of_0_or_more_is_a_count(value):
    obj = {"modelUsage": {"m": {**_TREE, "inputTokens": value}}}
    assert _usage(**obj).prompt_tokens == 10
    assert "input" in reported_counts(json.loads(_record(**obj)))


def test_a_whole_count_is_summed_exactly_past_the_float_range_of_whole_numbers():
    big = 2**53 + 1
    assert _usage(modelUsage={"m": {**_TREE, "inputTokens": big}}).prompt_tokens == big


@pytest.mark.parametrize("value, reported", [(-2.5, False), (-0.5, False), (0.0, True), (0.5, True)])
def test_a_float_count_is_reported_from_0_up(value, reported):
    obj = {"modelUsage": {"m": {**_TREE, "outputTokens": value}}}
    assert ("output" in reported_counts(json.loads(_record(**obj)))) is reported
    assert _usage(**obj).completion_tokens == 0


def test_a_whole_count_past_the_float_range_is_a_count():
    huge = 10**400
    obj = {"modelUsage": {"m": {**_TREE, "outputTokens": huge}}, "num_turns": huge}
    usage = _usage(**obj)
    assert usage.completion_tokens == huge
    assert usage.n_calls == huge
    assert "output" in reported_counts(json.loads(_record(**obj)))
    assert solver_error(_error(usage={"output_tokens": huge}, num_turns=huge)) is None


def test_a_count_of_0_is_a_reported_count():
    obj = {"modelUsage": {"m": {**_TREE, "cacheReadInputTokens": 0}}}
    assert _usage(**obj).cache_read_tokens == 0
    assert reported_counts(json.loads(_record(**obj))) == {"input", "output", "cache_read", "cache_write"}


@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_a_num_turns_that_is_not_a_count_leaves_one_call(bad):
    assert _usage(num_turns=bad).n_calls == 1


@pytest.mark.parametrize("turns, calls", [(0, 1), (1, 1), (3, 3), (3.0, 3)])
def test_a_num_turns_of_0_or_more_is_the_call_count_and_0_stays_one_call(turns, calls):
    assert _usage(num_turns=turns).n_calls == calls


def _error(**fields) -> str:
    return _record(is_error=True, terminal_reason="api_error", result="API Error: flagged", **fields)


@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_solver_error_reports_an_error_whose_output_tokens_are_not_a_count(bad):
    message = solver_error(_error(usage={"output_tokens": bad}, num_turns=3))
    assert message == "api_error: API Error: flagged"


@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_solver_error_reports_an_error_whose_num_turns_is_not_a_count(bad):
    message = solver_error(_error(usage={"output_tokens": 5}, num_turns=bad))
    assert message == "api_error: API Error: flagged"


@pytest.mark.parametrize("tokens, turns", [(0, 3), (5, 1), (5, 0), (0, 0)])
def test_solver_error_reports_an_error_with_no_output_or_a_single_turn(tokens, turns):
    assert solver_error(_error(usage={"output_tokens": tokens}, num_turns=turns)) == "api_error: API Error: flagged"


def test_solver_error_returns_none_for_an_error_after_an_attempt_of_one_token_and_two_turns():
    assert solver_error(_error(usage={"output_tokens": 1}, num_turns=2)) is None


def test_solver_error_returns_none_for_an_error_after_an_attempt_with_good_counts():
    assert solver_error(_error(usage={"output_tokens": 5}, num_turns=3)) is None
    assert solver_error(_error(usage={"output_tokens": 5.0}, num_turns=3.0)) is None
