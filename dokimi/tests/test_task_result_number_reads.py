# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A count of a result row's ``metrics`` is a whole number of 0 or more, else it is not reported (#2243).

``summarize_task_results`` read the token counts with ``int(as_float(...))``, so a negative was summed and a
fraction truncated, and added the values of ``operations_by_type`` as they came. A row is read here from its JSON
text, as a ``task_runs`` file read back gives it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from dokimi.harnesses.runner import summarize_task_results

_TOKEN_KEYS = ["prompt_tokens", "completion_tokens", "total_tokens", "cache_read_tokens", "cache_write_tokens"]
_NOT_COUNTS = ["-5", "2.7", "NaN", "Infinity", "-Infinity", "true", "false", '"7"', "null", "[3]", "-0.5"]


def _row(metrics_text: str, harness: str = "h") -> dict[str, Any]:
    text = f'{{"harness": "{harness}", "task": "t", "passed": true, "reward": 1.0, "metrics": {metrics_text}}}'
    row: dict[str, Any] = json.loads(text)
    return row


def _tokens(*rows: dict[str, Any]) -> dict[str, Any]:
    cost: dict[str, Any] = summarize_task_results(list(rows))["per_harness"]["h"]["cost"]
    return {key: cost[key] for key in _TOKEN_KEYS}


def _all_keys(literal: str) -> str:
    return "{" + ", ".join(f'"{key}": {literal}' for key in _TOKEN_KEYS) + "}"


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_a_token_count_that_is_not_a_count_is_reported_as_missing(literal):
    assert _tokens(_row(_all_keys(literal))) == dict.fromkeys(_TOKEN_KEYS)


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_a_token_count_that_is_not_a_count_leaves_the_sum_of_the_other_rows_alone(literal):
    assert _tokens(_row(_all_keys(literal)), _row(_all_keys("10"))) == dict.fromkeys(_TOKEN_KEYS, 10)


@pytest.mark.parametrize("literal, expected", [("0", 0), ("7", 7), ("3.0", 3), ("1" + "0" * 400, 10**400)])
def test_a_whole_token_count_is_summed_exactly(literal, expected):
    assert _tokens(_row(_all_keys(literal)), _row(_all_keys("1"))) == dict.fromkeys(_TOKEN_KEYS, expected + 1)


def test_a_token_count_of_zero_is_a_reported_count():
    assert _tokens(_row(_all_keys("0"))) == dict.fromkeys(_TOKEN_KEYS, 0)


def test_each_token_key_is_read_on_its_own():
    metrics = '{"prompt_tokens": -5, "completion_tokens": 4, "total_tokens": 2.5, "cache_read_tokens": 6}'
    assert _tokens(_row(metrics)) == {"prompt_tokens": None, "completion_tokens": 4, "total_tokens": None,
                                      "cache_read_tokens": 6, "cache_write_tokens": None}


def _by_type(*rows: dict[str, Any]) -> dict[str, Any]:
    stats: dict[str, Any] = summarize_task_results(list(rows))["per_harness"]["h"]
    return stats["operations_by_type"]


@pytest.mark.parametrize("literal", ['"3"', "-2", "NaN", "Infinity", "-Infinity", "true", "2.5", "null", "[1]"])
def test_an_operation_count_that_is_not_a_count_is_left_out_of_operations_by_type(literal):
    row = _row('{"operations_by_type": {"bad": %s, "ok": 4, "whole": 2.0}}' % literal)
    assert _by_type(row, _row('{"operations_by_type": {"ok": 1}}')) == {"ok": 5, "whole": 2}


@pytest.mark.parametrize("shape", ["null", "[1]", '"x"', "7", "true"])
def test_operations_by_type_that_is_not_an_object_is_skipped(shape):
    row = _row('{"operation_count": 3, "operations_by_type": %s, "total_tokens": 9}' % shape)
    assert _by_type(row) == {}
    assert _tokens(row)["total_tokens"] == 9


@pytest.mark.parametrize("shape", ["null", "[1]", '"x"', "7"])
@pytest.mark.parametrize("baseline", [None, "b"])
def test_metrics_that_is_not_an_object_is_read_as_empty(shape, baseline):
    rows = [_row(shape), _row("{}", "b")]
    stats = summarize_task_results(rows, baseline_harness=baseline)["per_harness"]["h"]
    assert (stats["n"], stats["passed"], stats["errored"], stats["operation_count"]) == (1, 1, 0, 0)
    assert stats["operations_by_type"] == {}
    assert stats["cost"]["total_tokens"] is None
