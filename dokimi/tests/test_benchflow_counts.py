# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A count of a BenchFlow ``result.json`` is a finite number of 0 or more, or it is not reported (#2006).

``json.loads`` accepts ``NaN``, ``Infinity`` and ``-Infinity``, so the text of a ``result.json`` can carry them;
each of the seven counts ``parse_result`` reads is then the same as a count the file does not hold.
"""

import json

import pytest

from dokimi.harnesses.benchflow import _load_json, parse_result

_AGENT = "agent_result"
_READS = [
    (_AGENT, "n_input_tokens", "prompt_tokens"),
    (_AGENT, "n_output_tokens", "completion_tokens"),
    (_AGENT, "n_cache_read_tokens", "cache_read_tokens"),
    (_AGENT, "n_cache_creation_tokens", "cache_write_tokens"),
    (_AGENT, "total_tokens", "total_tokens"),
    (None, "n_tool_calls", "n_tool_calls"),
    (None, "n_skill_invocations", "n_skill_invocations_benchflow"),
]
_NOT_COUNTS = ["NaN", "Infinity", "-Infinity", "1e999", "-1e999", "-5", "-0.5", "true", "false", '"12"', "null", "[3]", "{}"]
_SENTINEL = "@@count@@"


def _result_text(scope, key, literal):
    """The text of a ``result.json`` whose ``scope.key`` is the JSON ``literal`` (left out when ``literal`` is None)."""
    result = {
        "rewards": {"reward": 1.0},
        "n_tool_calls": 6,
        "n_skill_invocations": 2,
        _AGENT: {
            "n_input_tokens": 220000, "n_output_tokens": 8225, "n_cache_read_tokens": 150000,
            "n_cache_creation_tokens": 20000, "total_tokens": 228225, "usage_source": "provider_response",
        },
    }
    holder = result[scope] if scope else result
    if literal is None:
        del holder[key]
    else:
        holder[key] = _SENTINEL
    return json.dumps(result).replace(json.dumps(_SENTINEL), literal or "")


def _metrics(tmp_path, scope, key, literal):
    path = tmp_path / "result.json"
    path.write_text(_result_text(scope, key, literal), encoding="utf-8")
    return parse_result(_load_json(path))[1]


@pytest.mark.parametrize("scope, key, metric", _READS)
@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_a_value_that_is_not_a_count_reads_as_a_missing_count(tmp_path, scope, key, metric, literal):
    missing = _metrics(tmp_path, scope, key, None)
    assert metric not in missing
    assert _metrics(tmp_path, scope, key, literal) == missing


@pytest.mark.parametrize("scope, key, metric", _READS)
@pytest.mark.parametrize("literal, expected", [("0", 0), ("7", 7), ("7.0", 7), ("3.5", 3), ("123456789012345678901234567890", 123456789012345678901234567890)])
def test_a_finite_count_of_0_or_more_is_kept(tmp_path, scope, key, metric, literal, expected):
    assert _metrics(tmp_path, scope, key, literal)[metric] == expected
