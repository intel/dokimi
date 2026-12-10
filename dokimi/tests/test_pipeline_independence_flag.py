# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi run`` stores the same ``evaluator_independence_warning`` that ``dokimi eval`` does."""

from __future__ import annotations

import json

import pytest

from dokimi.orchestrator.pipeline import EvaluationPipeline
from dokimi.orchestrator.pipeline_settings import EvaluationSettings


@pytest.mark.parametrize("provider, model, judge_provider, judge_model, expected", [
    ("anthropic", "claude-sonnet-5-5", "amazon-bedrock", "claude-sonnet-5-5", True),  # one model, two routes
    ("anthropic", "claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5", True),
    ("amazon-bedrock", "us.anthropic.claude-sonnet-5-5-v1:0", "amazon-bedrock", "claude-sonnet-5-5", True),
    ("anthropic", "claude-sonnet-5-5", "anthropic", "claude-haiku-5-5", False),
    ("claude-cli", "sonnet", "amazon-bedrock", "claude-sonnet-5-5", True),  # a CLI alias is its family's full id
])
def test_the_stored_flag_follows_the_same_model_rule(tmp_path, monkeypatch, provider, model, judge_provider,
                                                     judge_model, expected):
    from tests.pipeline_fakes import QUESTIONS, EmptyDocClient

    class FakeJudge:
        def __init__(self, **kwargs):
            self.model, self.provider = kwargs["model"], kwargs["provider"]

        def score_answer(self, **kwargs):
            return {"aggregate": 50.0}

    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    monkeypatch.setattr("dokimi.eval.arm_runner.llm_call_with_usage", lambda **kw: ("an answer", usage))
    monkeypatch.setattr("dokimi.orchestrator.pipeline.create_doc_source_client", lambda source: EmptyDocClient())
    monkeypatch.setattr("dokimi.eval.Judge", FakeJudge)
    pipeline = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=tmp_path, description="d", model=model,
                                  provider=provider,
                                  judge_model=judge_model, judge_provider=judge_provider))

    pipeline._evaluate_answers(pipeline._generate_answers(QUESTIONS, concurrency=1))

    evaluation = json.loads(pipeline.eval_path.read_text(encoding="utf-8"))
    assert evaluation["run_metadata"]["evaluator_independence_warning"] is expected
