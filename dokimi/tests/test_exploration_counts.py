# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A count of a ``DOKIMI_OP`` line is a finite number of 0 or more, or it is not reported (#2100).

``json.loads`` accepts ``NaN``, ``Infinity`` and ``-Infinity``, so the metadata a harness script prints can carry them.
The four reads (``citation_count``, ``total_tokens``, ``prompt_tokens`` + ``completion_tokens`` and the main agent's
``total_tokens``) read such a value as the count a line does not hold, with the rule of ``claude_json._count``.
"""

import json

import pytest

from dokimi.harnesses import exploration, models
from dokimi.harnesses.operations import load_operations

_NOT_COUNTS = ["NaN", "Infinity", "-Infinity", "-4", "true", '"abc"']


def _op(metadata: str):
    """The operation a ``DOKIMI_OP`` line with this JSON ``metadata`` loads as."""
    line = 'DOKIMI_OP {"type": "subagent", "name": "s", "metadata": %s}' % metadata
    (op,) = load_operations(None, line, "")
    return op


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_an_unusable_citation_count_falls_through_to_the_cited_paths(literal):
    cited = '"citation_paths": ["a.py"]'
    assert exploration._subagent_returned_evidence(_op('{"citation_count": %s, %s}' % (literal, cited))) is True
    assert exploration._subagent_returned_evidence(_op('{"citation_count": %s}' % literal)) is False
    assert exploration._subagent_returned_evidence(_op('{}')) is False


def test_a_citation_count_of_0_or_more_decides_before_the_paths():
    cited = '"citation_paths": ["a.py"]'
    assert exploration._subagent_returned_evidence(_op('{"citation_count": 0, %s}' % cited)) is False
    assert exploration._subagent_returned_evidence(_op('{"citation_count": 1}')) is True
    assert exploration._subagent_returned_evidence(_op('{"citation_count": 2.7}')) is True
    assert exploration._subagent_returned_evidence(_op('{"citation_count": 3.0}')) is True


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_an_unusable_total_tokens_is_absent_so_the_sum_of_the_parts_stands_in(literal):
    assert exploration._op_token_count(_op('{"total_tokens": %s}' % literal)) is None
    assert exploration._op_token_count(_op('{"total_tokens": %s, "prompt_tokens": 4, "completion_tokens": 5}' % literal)) == 9


@pytest.mark.parametrize("literal", _NOT_COUNTS)
@pytest.mark.parametrize("part", ["prompt_tokens", "completion_tokens"])
def test_a_part_of_the_sum_that_is_not_a_count_makes_the_sum_unknown(part, literal):
    other = "completion_tokens" if part == "prompt_tokens" else "prompt_tokens"
    assert exploration._op_token_count(_op('{"%s": %s}' % (part, literal))) is None
    assert exploration._op_token_count(_op('{"%s": %s, "%s": 5}' % (part, literal, other))) is None


def test_counts_of_0_or_more_are_kept_and_a_missing_part_adds_0():
    assert exploration._op_token_count(_op('{"total_tokens": 0, "prompt_tokens": 4}')) == 0
    assert exploration._op_token_count(_op('{"total_tokens": 2.7}')) == 2
    assert exploration._op_token_count(_op('{"total_tokens": 3.0}')) == 3
    assert exploration._op_token_count(_op('{"prompt_tokens": 4}')) == 4
    assert exploration._op_token_count(_op('{"completion_tokens": 5}')) == 5
    assert exploration._op_token_count(_op('{"prompt_tokens": 0, "completion_tokens": 0}')) == 0


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_an_op_with_an_unusable_count_is_an_unmeasured_subagent_in_the_summary(literal):
    known = _op('{"total_tokens": 7}')
    unusable = _op('{"citation_count": %s, "total_tokens": %s}' % (literal, literal))
    alone = exploration.summarize_exploration([unusable], main_tokens=100)
    assert alone["subagent_tokens"] is None
    assert alone["subagent_tokens_complete"] is False
    assert alone["full_system_tokens"] is None
    both = exploration.summarize_exploration([known, unusable], main_tokens=100)
    assert both["subagent_tokens"] == 7
    assert both["subagent_tokens_complete"] is False
    assert both["full_system_tokens"] is None


@pytest.mark.parametrize("literal", _NOT_COUNTS)
def test_an_unusable_total_tokens_of_the_main_agent_is_an_unmeasured_total(literal):
    metrics = json.loads('{"total_tokens": %s}' % literal)
    summary = models._exploration_metrics([_op('{"total_tokens": 7}')], metrics)
    assert summary["main_agent_tokens"] is None
    assert summary["full_system_tokens"] is None
    assert summary["subagent_tokens"] == 7


def test_a_total_tokens_of_the_main_agent_that_is_a_count_is_kept():
    for literal, expected in (("0", 0), ("2.7", 2), ("3.0", 3), ("11", 11)):
        summary = models._exploration_metrics([_op('{"total_tokens": 7}')], json.loads('{"total_tokens": %s}' % literal))
        assert summary["main_agent_tokens"] == expected
        assert summary["full_system_tokens"] == expected + 7
    assert models._exploration_metrics([_op('{"total_tokens": 7}')], {})["main_agent_tokens"] is None
