# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for the evidence a skill proposal's holdout uses."""

import json
import shutil

import pytest

from dokimi import llm
from dokimi.eval import leakgate
from dokimi.eval.arm_summary import cost_summary
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.external.skill_holdout import Holdout, proposal_references, run_spend

TRUTH = "Time travel requires a flux capacitor and enough energy to drive the modified vehicle."
GRADING = "Explain how the auxiliary electric motor supplies current to the backup battery during startup."


@pytest.mark.parametrize("from_topics", [False, True])
def test_holdout_overlap_checks_judge_ground_truth_alongside_grading(from_topics):
    question = {
        "id": "q1", "question": "What enables time travel?",
        "grading": {"checks": [{"type": "judge", "reference": GRADING}]},
        **({"expected_topics": [TRUTH]} if from_topics else {"ground_truth_chunk": TRUTH}),
    }
    prepared = proposal_references(question, from_topics)
    for reference in (TRUTH, GRADING):
        assert leakgate.run({"SKILL.md": reference}, [prepared])["status"] == leakgate.BLOCKED
    assert len(question["grading"]["checks"]) == 1


@pytest.fixture
def grading_holdout(tmp_path, monkeypatch):
    """Exercise the real arms and judge paths with a scripted model."""
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", "")
    question = {"id": "q1", "question": "What enables time travel?", "grading": {"checks": [
        {"type": "judge", "reference": GRADING}, {"type": "judge", "reference": TRUTH},
        {"type": "judge", "reference": "Excluded text", "negate": True},
    ]}}
    arms = ArmsRunConfig(product="oneTBB", provider="anthropic", model="claude-haiku-5-5",
                         judge=True, judge_model="gpt-6.2-sol", judge_provider="openai", judge_context="baseline")
    holdout = Holdout(tmp_path / "questions.json", {"q1": question}, arms)
    source = tmp_path / "original"
    out = tmp_path / "out"
    out.mkdir()
    (out / "proposal.md").write_text("Proposal\n", encoding="utf-8")
    frozen = tmp_path / "frozen"
    seed, draft = (frozen / variant / "guide" for variant in ("seed", "draft"))
    for bundle, body in ((source, "Original"), (out / "guide", "Draft")):
        bundle.mkdir()
        (bundle / "SKILL.md").write_text(
            f"---\nname: guide\ndescription: Use the guide\n---\n\n{body} instructions.\n", encoding="utf-8",
        )
    shutil.copytree(source, seed)
    shutil.copytree(out / "guide", draft)
    verdict = json.dumps({key: 80 for key in (
        "correctness", "completeness", "specificity", "code_quality", "actionability", "factual_grounding", "aggregate",
    )})
    fake = llm.FakeAdapter(respond=lambda req: verdict if req.model == arms.judge_model else "An answer")
    with llm.use_adapter(fake):
        holdout.evaluate(seed, draft, out, seed_source=source)
    shutil.rmtree(frozen)
    return fake.requests, arms, out, source


def test_grading_only_holdout_references_reach_judge(grading_holdout):
    requests, arms, _, _ = grading_holdout
    judge = [llm.prompt_text(req) for req in requests if req.model == arms.judge_model]
    answerer = [llm.prompt_text(req) for req in requests if req.model == arms.model]
    assert len(judge) == len(answerer) == 3
    assert all(TRUTH in prompt and GRADING in prompt and "Excluded text" not in prompt for prompt in judge)
    assert all(TRUTH not in prompt and GRADING not in prompt for prompt in answerer)


def test_holdout_arms_keep_persistent_skill_paths(grading_holdout):
    _, _, out, source = grading_holdout
    for variant, bundle in (("seed", source), ("draft", out / "guide")):
        artifact = json.loads((out / f"holdout-{variant}.json").read_text(encoding="utf-8"))
        metadata = artifact["answers"][0]["arms"]["skill:guide"]["metadata"]
        assert metadata["skill_path"] == str(bundle / "SKILL.md")
        assert (bundle / "SKILL.md").is_file()


@pytest.mark.parametrize(("fresh", "cached_calls", "expected_cost"), [
    (False, 1, 0.0), (True, 1, 0.5), (False, 0, None), (True, 0, 0.5),
])
def test_run_spend_counts_only_fresh_answer_usage(fresh, cached_calls, expected_cost):
    metrics = {"total_tokens": 110, "prompt_tokens": 100, "completion_tokens": 10, "cost_usd": 0.5}
    cached = {"answer": "A", "replayed": True, "metrics": {**metrics, "n_calls": cached_calls}}
    rows = [{"question_id": "cached", "arms": {"skill": cached}}]
    if fresh:
        rows.append({"question_id": "paid", "arms": {"skill": {"answer": "B", "metrics": metrics}}})
    judge = {"calls": 0, "cost_known_calls": 0, "cost_usd": None, "total_tokens": 0,
             "prompt_tokens": 0, "completion_tokens": 0}
    spend = run_spend({"judge_metrics": judge, "cost_summary": cost_summary(rows)})
    assert spend.usd == expected_cost
    assert spend.total_tokens == (110 if fresh else 0)
    assert spend.prompt_tokens == (100 if fresh else 0)
    assert spend.completion_tokens == (10 if fresh else 0)
    assert spend.calls == cached_calls + int(fresh)
    assert spend.replayed_calls == cached_calls
