# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What the panel's grader loop owes its votes that the single judge already had (#229 P1-4).

``tests/test_grader_characterization.py`` pins what the shared loop sends; these pin the
two panel defects #229 lists: panelists with the same request sharing one sample, and a
panel that records no usage.
"""

from __future__ import annotations

import json

import pytest

from dokimi import caching
from dokimi.eval.panel import SCORE_FIELDS, JudgeConfig, JudgePanel


def _reply(score: int) -> str:
    return json.dumps({"reasoning": "r", **{k: score for k in SCORE_FIELDS}})


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(caching.RESPONSE_CACHE_ENV, str(tmp_path))
    return tmp_path


def _expert(model: str = "gpt-x") -> JudgeConfig:
    return JudgeConfig(role="technical_expert", model=model, provider="openai")


def _aggregates(panel: JudgePanel) -> list:
    return sorted(v.aggregate for v in panel.evaluate("q", "a", "L").votes)


def test_two_panelists_of_one_role_are_two_samples_with_the_cache_on(provider_calls, cache_dir):
    # #229 P1-4: "two samples of one role would share a cache entry". Each must be its own draw,
    # so the first run asks both and a rerun replays both, not one reply as two votes.
    provider_calls.push(_reply(40), _reply(80))
    panel = JudgePanel(judges=[_expert(), _expert()], concurrency=1)
    assert _aggregates(panel) == [40.0, 80.0]
    assert len(provider_calls.calls) == 2

    provider_calls.reset()
    assert _aggregates(JudgePanel(judges=[_expert(), _expert()], concurrency=1)) == [40.0, 80.0]
    assert provider_calls.calls == []


def test_panelists_with_different_requests_keep_draw_zero(provider_calls, cache_dir):
    # Another model, role or sampling is another request: its cache entry is its own at draw 0, as
    # before, so a cache written by an earlier panel still replays.
    panel = JudgePanel(judges=[_expert(), _expert("gpt-y"),
                               JudgeConfig(role="doc_reviewer", model="gpt-x", provider="openai"),
                               JudgeConfig(role="technical_expert", model="gpt-x", provider="openai",
                                           temperature=0.0),
                               _expert("openai/gpt-x"),  # on openai the cache keys on the name as given
                               _expert()])
    assert [j.draw for j in panel.judges] == [0, 0, 0, 0, 0, 1]


def test_two_spellings_of_one_openrouter_route_are_two_samples(provider_calls, cache_dir):
    # PR #1818 review: openai/x and openrouter/openai/x on OpenRouter are one request (the cache
    # keys both on openrouter/openai/x), so they must be draws 0 and 1, not one reply counted twice.
    spellings = [JudgeConfig(role="technical_expert", model=m, provider="openrouter")
                 for m in ("openai/gpt-4o-mini", "openrouter/openai/gpt-4o-mini")]
    provider_calls.push(_reply(40), _reply(80))
    panel = JudgePanel(judges=spellings, concurrency=1)
    assert [j.draw for j in panel.judges] == [0, 1]
    assert _aggregates(panel) == [40.0, 80.0]
    assert len(provider_calls.calls) == 2


def test_two_aliases_of_one_provider_are_two_samples(provider_calls, cache_dir):
    # google and gemini both name google-vertex, and the cache key holds no provider: one request.
    aliases = [JudgeConfig(role="technical_expert", model="gemini-2.5-pro", provider=p) for p in ("google", "gemini")]
    provider_calls.push(_reply(40), _reply(80))
    panel = JudgePanel(judges=aliases, concurrency=1)
    assert [j.draw for j in panel.judges] == [0, 1]
    assert _aggregates(panel) == [40.0, 80.0]
    assert len(provider_calls.calls) == 2


_ANSWERS = [{
    "question_id": "q0", "question_text": "How?",
    "with_docs": {"answer": "Use parallel_for.", "retrieved_docs": [], "doc_source": "context7"},
    "without_docs": {"answer": "Use a loop."},
}]


def test_the_panel_eval_artifact_carries_every_panelists_usage(provider_calls, tmp_path):
    # #229 P1-4: the panel "records no usage". Two answers x three roles are six calls, each with
    # the fake provider's 10 prompt and 5 completion tokens; the artifact says so as a judge's does.
    out = tmp_path / "panel.json"
    JudgePanel().evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=out)
    metrics = json.loads(out.read_text(encoding="utf-8"))["judge_metrics"]
    assert len(provider_calls.calls) == 6
    assert metrics == {
        "calls": 6, "replayed_calls": 0, "cost_known_calls": 0, "cost_usd": None, "prompt_tokens": 60,
        "completion_tokens": 30, "total_tokens": 90, "redrawn_judgements": 0,
    }


def test_each_panel_eval_artifact_counts_its_own_batch_only(provider_calls, tmp_path):
    # PR #1818 review: a second batch on one panel wrote the first batch's calls into its own
    # judge_metrics too. One panelist on one answer is two calls (with and without docs) per batch.
    panel = JudgePanel(judges=[_expert()])
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    panel.evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=first)
    panel.evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=second)
    calls = [json.loads(p.read_text(encoding="utf-8"))["judge_metrics"]["calls"] for p in (first, second)]
    assert len(provider_calls.calls) == 4
    assert calls == [2, 2]


def test_each_judge_eval_artifact_counts_its_own_batch_only(provider_calls, tmp_path):
    # The single judge kept every earlier batch's calls in judge_metrics too, as the panel did.
    from dokimi.eval.judge import Judge

    judge = Judge(model="gpt-x", provider="openai")
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    judge.evaluate_answers("oneTBB", _ANSWERS, output_path=first)
    judge.evaluate_answers("oneTBB", _ANSWERS, output_path=second)
    calls = [json.loads(p.read_text(encoding="utf-8"))["judge_metrics"]["calls"] for p in (first, second)]
    assert len(provider_calls.calls) == 4
    assert calls == [2, 2]


def test_the_arms_record_of_a_panel_has_judge_metrics_and_a_rep_starts_from_zero(provider_calls):
    from dokimi.commands.arms_reps import _reset_judge_usage
    from dokimi.eval.arm_runner import ArmRunner
    from dokimi.treatments import BaselineTreatment

    provider_calls.push("not json", _reply(60))
    panel = JudgePanel(judges=[_expert()])
    panel.score_answer(library_name="L", question="q", answer="a")
    metrics = ArmRunner([BaselineTreatment()]).build_output("oneTBB", [], [], judge=panel)["judge_metrics"]
    assert (metrics["calls"], metrics["total_tokens"], metrics["redrawn_judgements"]) == (2, 30, 1)

    _reset_judge_usage(panel)  # what `arms run --reps` does between reps
    assert (panel.usage_metrics()["calls"], panel.usage_metrics()["redrawn_judgements"]) == (0, 0)


def test_a_replayed_panel_vote_is_counted_as_replayed_with_no_tokens(provider_calls, cache_dir):
    provider_calls.push(_reply(60))
    JudgePanel(judges=[_expert()]).score_answer(library_name="L", question="q", answer="a")
    rerun = JudgePanel(judges=[_expert()])
    rerun.score_answer(library_name="L", question="q", answer="a")
    metrics = rerun.usage_metrics()
    assert (metrics["calls"], metrics["replayed_calls"], metrics["total_tokens"]) == (1, 1, 0)


def test_the_panel_eval_artifact_names_the_models_its_aliases_resolved_to(tmp_path, monkeypatch):
    # As a single judge's record does (judge_resolved_models), for a CLI panelist's alias.
    from dokimi.eval import panel as panel_mod
    from dokimi.metrics.usage import UsageRecord

    monkeypatch.setattr(panel_mod, "llm_call_with_usage",
                        lambda *a, **k: (_reply(60), UsageRecord(resolved_model="claude-opus-5-5")))
    out = tmp_path / "panel.json"
    JudgePanel(judges=[_expert()]).evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=out)
    assert json.loads(out.read_text(encoding="utf-8"))["judge_resolved_models"] == ["claude-opus-5-5"]


def test_each_panel_eval_artifact_names_only_the_models_of_its_own_batch(tmp_path, monkeypatch):
    # PR #1818 review: the batch reset kept the resolved names, so a second artifact also named a
    # snapshot that only judged the first batch.
    from dokimi.eval import panel as panel_mod
    from dokimi.metrics.usage import UsageRecord

    snapshot = ["first-snapshot"]
    monkeypatch.setattr(panel_mod, "llm_call_with_usage",
                        lambda *a, **k: (_reply(60), UsageRecord(resolved_model=snapshot[0])))
    panel = JudgePanel(judges=[_expert()])
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    panel.evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=first)
    snapshot[0] = "second-snapshot"
    panel.evaluate_answers(_ANSWERS, library_name="oneTBB", output_path=second)
    named = [json.loads(p.read_text(encoding="utf-8"))["judge_resolved_models"] for p in (first, second)]
    assert named == [["first-snapshot"], ["second-snapshot"]]


def test_the_default_panel_on_an_ask_question_is_three_samples_with_the_cache_on(provider_calls, cache_dir):
    # Every role gets the same ask-rubric prompt, so the three roles of one model send one request.
    from dokimi.eval.ask_outcome import ASK, ASK_DIMS

    def ask_votes() -> list:
        verdict = JudgePanel(concurrency=1).evaluate("q", "a", "L", expected_outcome=ASK)
        return sorted(v.aggregate for v in verdict.votes)

    provider_calls.push(*(json.dumps({"reasoning": "r", **{k: s for k in ASK_DIMS}}) for s in (10, 50, 90)))
    assert ask_votes() == [10.0, 50.0, 90.0]
    assert len(provider_calls.calls) == 3

    provider_calls.reset()
    assert ask_votes() == [10.0, 50.0, 90.0]
    assert provider_calls.calls == []


def test_the_default_panel_on_an_answer_keeps_draw_zero_for_every_role(provider_calls, monkeypatch):
    # Each role's answer prompt is its own request, so a cache an earlier panel wrote still replays.
    from dokimi import llm

    draws, complete = [], llm.LLM.complete
    monkeypatch.setattr(llm.LLM, "complete",
                        lambda self, prompt, **kw: draws.append(kw["draw"]) or complete(self, prompt, **kw))
    JudgePanel(concurrency=1).evaluate("q", "a", "L")
    assert draws == [0, 0, 0]
