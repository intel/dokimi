# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``usage`` block of a ``codex exec --json`` reply: a count that is not a whole number of 0 or more is 0."""

from __future__ import annotations

import json

import pytest

from dokimi import llm_cli, process

# json.dumps writes NaN and Infinity as the bare tokens json.loads accepts.
_NOT_COUNTS = [
    pytest.param("n/a", id="text"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="minus-inf"),
    pytest.param(-5, id="negative"),
    pytest.param(True, id="true"),
    pytest.param(None, id="null"),
    pytest.param(3.5, id="fractional"),
]
_GOOD = {"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": 2}
_FIELDS = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens",
           "cached_input_tokens": "cache_read_tokens"}


def _parse(usage: dict) -> object:
    events = [{"type": "item.completed", "item": {"type": "agent_message", "text": "PONG"}},
              {"type": "turn.completed", "usage": usage}]
    stdout = "\n".join(json.dumps(e) for e in events).encode()
    done = process.Completed(argv=("codex",), returncode=0, stdout_bytes=stdout)
    return llm_cli._codex_parse(done, "gpt", "codex-cli").usage


def test_a_good_usage_block_is_read_as_it_is():
    usage = _parse(_GOOD)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens, usage.cache_read_tokens) == (7, 3, 10, 2)
    assert usage.cache_write_tokens == 0


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("bad", _NOT_COUNTS)
def test_a_codex_count_that_is_not_a_count_is_0_and_the_others_are_kept(field, bad):
    usage = _parse({**_GOOD, field: bad})
    for key, attr in _FIELDS.items():
        assert getattr(usage, attr) == (0 if key == field else _GOOD[key])
    assert usage.total_tokens == usage.prompt_tokens + usage.completion_tokens
