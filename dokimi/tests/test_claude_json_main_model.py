# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The model a ``claude -p`` result names when no ``--model`` was given: the ``modelUsage`` entry that cost the most."""

from __future__ import annotations

import json

import pytest

from dokimi.harnesses.claude_json import _parse_claude_json

# A costUSD that is not a finite number of 0 or more: it counts as 0, so it never outranks a real cost.
_UNKNOWN_COSTS = [
    pytest.param({"costUSD": float("nan")}, id="nan"),
    pytest.param({"costUSD": float("inf")}, id="inf"),
    pytest.param({"costUSD": float("-inf")}, id="minus-inf"),
    pytest.param({"costUSD": -5.0}, id="negative"),
    pytest.param({"costUSD": "9"}, id="numeric-string"),
    pytest.param({"costUSD": "n/a"}, id="text"),
    pytest.param({"costUSD": True}, id="true"),
    pytest.param({"costUSD": None}, id="null"),
    pytest.param({"inputTokens": 1}, id="no-cost"),
    pytest.param(["costUSD", 9], id="not-a-dict"),
]


def _model(model_usage: dict) -> str:
    """The model :func:`_parse_claude_json` records for a result carrying *model_usage*, with no ``--model``."""
    usage = _parse_claude_json(json.dumps({"type": "result", "modelUsage": model_usage}), "t", "", 1.0)
    assert usage is not None
    return usage.model


@pytest.mark.parametrize("helper", _UNKNOWN_COSTS)
def test_an_unknown_cost_never_outranks_the_costliest_model_in_either_key_order(helper):
    assert _model({"helper": helper, "main": {"costUSD": 1.0}}) == "main"
    assert _model({"main": {"costUSD": 1.0}, "helper": helper}) == "main"


@pytest.mark.parametrize("first, second", [
    pytest.param({"costUSD": -1.0}, {"costUSD": None}, id="negative-then-null"),
    pytest.param({"costUSD": None}, {"costUSD": True}, id="null-then-true"),
])
def test_a_model_usage_whose_every_cost_is_unknown_names_its_first_model(first, second):
    # Each unknown cost is 0, neither less nor more than another, so the tie keeps the first key.
    assert _model({"first": first, "second": second}) == "first"
