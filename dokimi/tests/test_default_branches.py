# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Branches of the default-model change that the other tests leave unpinned."""

from __future__ import annotations

import pytest

from dokimi.cli import build_parser
from dokimi.judge_rule import JudgeIsAnswerer
from dokimi.novelty.client import default_judge
from dokimi.defaults import (
    DEFAULT_ANSWER_PROVIDER, DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER,
)


def test_routing_provider_default_is_the_answer_provider():
    a = build_parser().parse_args(["skill", "routing", "skill:x", "--competitors", "skill:y"])
    assert a.provider == DEFAULT_ANSWER_PROVIDER


def test_tools_preference_provider_default_is_the_answer_provider():
    a = build_parser().parse_args(["tools", "preference", "--groups", "g.json", "--model", "m"])
    assert a.provider == DEFAULT_ANSWER_PROVIDER


@pytest.mark.parametrize("measured", [
    "anthropic/claude-sonnet-5-5", "openrouter/anthropic/claude-sonnet-5-5", "us.anthropic.claude-sonnet-5-5",
])
def test_measuring_the_default_judge_under_any_prefix_moves_the_judge(measured):
    # an Anthropic answerer is judged by the default judge (OpenAI), whatever the prefix
    assert default_judge(measured) == (DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER)


def test_an_openai_answerer_has_no_default_judge_of_its_own_family():
    # the default judge is OpenAI, so an OpenAI answerer must pass --judge-model
    with pytest.raises(JudgeIsAnswerer, match="--judge-model"):
        default_judge("gpt-6.1-sol")

