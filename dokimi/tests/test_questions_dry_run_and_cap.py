# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval questions analyze|review`: --dry-run prices the calls and builds no client; --max-usd gates them.

Part of #94 (F1b, spend: paid-guards slice 3, the two question-quality leaves).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from dokimi import cli, llm, llm_pricing
from dokimi.metrics.usage import UsageRecord
from dokimi.questions import panel_reviewer, quality_analyzer
from dokimi.questions.panel_reviewer import QuestionPanelReviewer
from dokimi.questions.quality_analyzer import QuestionQualityAnalyzer
from dokimi.spend import SpendCap

QUESTIONS = ["What is oneTBB?", "How to use parallel_for?", "Explain task_arena internals"]


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _questions(tmp_path, items=QUESTIONS):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"questions": list(items)}), encoding="utf-8")
    return path


def _reply(difficulty: str = "beginner", trivial: bool = False, cost: float | None = 0.02) -> tuple[str, UsageRecord]:
    text = json.dumps({"difficulty": difficulty, "trivial": trivial, "reason": "test",
                       "flags": [], "reasoning": "ok", "domain_expert": 80})
    return text, UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=cost)


@pytest.fixture
def no_client(monkeypatch):
    """Any model call or client construction fails the test: a dry run and a refusal must make neither."""

    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", refuse)
    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage", refuse)
    monkeypatch.setattr(llm.LLM, "__init__", refuse)
    return refuse


@pytest.fixture
def priced(monkeypatch):
    """List prices come from ``state["price"]`` (None: unpriced); each pricing call is recorded."""
    state: dict[str, Any] = {"price": 0.01, "calls": []}

    def list_cost_usd(model, provider, prompt_tokens, completion_tokens):
        state["calls"].append((model, provider, prompt_tokens, completion_tokens))
        return state["price"]

    monkeypatch.setattr(llm_pricing, "list_cost_usd", list_cost_usd)
    return state


@pytest.mark.parametrize("leaf", ["analyze", "review"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_cli_login_usd_cap_refuses_before_any_client(tmp_path, monkeypatch, capsys, no_client, priced, leaf, dry_run):
    out = tmp_path / "report.json"
    args = ["eval", "questions", leaf, "--questions", str(_questions(tmp_path)), "--product", "oneTBB",
            "--model", "codex-cli/openai/gpt-4o", "--max-usd", "5", "--out", str(out)]
    if dry_run:
        args.append("--dry-run")

    assert _cli(monkeypatch, *args) == (0 if dry_run else 3)
    captured = capsys.readouterr()
    message = captured.out if dry_run else captured.err
    assert "a CLI login reports no charged price per call" in message
    assert ("refused before the first call" if dry_run else "no call was made") in message
    assert not out.exists()


# -- questions analyze ------------------------------------------------------------------------------

def test_analyze_dry_run_prices_one_call_per_question_and_writes_nothing(tmp_path, monkeypatch, capsys,
                                                                        no_client, priced):
    out = tmp_path / "quality.json"
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--out", str(out), "--dry-run") == 0
    text = capsys.readouterr().out
    assert "Estimate: 3 model calls" in text and "~$0.030000 at list prices" in text
    assert "Dry run: no model was called and nothing was written." in text
    assert not out.exists()
    assert len(priced["calls"]) == 3


def test_analyze_dry_run_prices_the_exact_classification_prompts(tmp_path, monkeypatch, no_client, priced):
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--dry-run") == 0
    expected = [len(quality_analyzer.CLASSIFY_PROMPT.format(library_name="oneTBB", question=q)) // 4 + 1
                for q in QUESTIONS]
    assert [call[2] for call in priced["calls"]] == expected


def test_analyze_max_usd_refuses_before_the_first_call_when_over_the_cap(tmp_path, monkeypatch, capsys,
                                                                         no_client, priced):
    priced["price"] = 1.0  # three calls at $1.00 is $3.00, over a $2 cap
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "2") == 3
    err = capsys.readouterr().err
    assert "--max-usd 2 stops it before the first call" in err and "no call was made" in err


def test_analyze_max_usd_refuses_an_unpriced_model_before_any_client(tmp_path, monkeypatch, capsys,
                                                                     no_client, priced):
    priced["price"] = None
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "5") == 3
    assert "the model has no list price" in capsys.readouterr().err


def test_analyze_max_usd_stop_mid_run_exits_1_and_writes_nothing(tmp_path, monkeypatch, priced):
    priced["price"] = 0.001  # the estimate (3 calls, $0.003) is within a $0.03 cap ...
    out = tmp_path / "quality.json"
    calls: list[str] = []

    def metered(prompt, **_kw):  # ... but each real call costs $0.02, so the cap is reached after two
        calls.append(prompt)
        return _reply(cost=0.02)

    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", metered)
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "0.03", "--concurrency", "1", "--out", str(out)) == 1
    assert len(calls) == 2  # the third call is refused before it is made
    assert not out.exists()


def test_analyze_within_the_cap_makes_its_calls(tmp_path, monkeypatch, priced):
    priced["price"] = 0.001
    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", lambda *a, **k: _reply(cost=0.001))
    out = tmp_path / "quality.json"
    assert _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "1", "--out", str(out)) == 0
    assert out.exists()


def test_analyzer_sums_each_call_into_its_spend():
    analyzer = QuestionQualityAnalyzer(concurrency=1)
    replies = iter([_reply(cost=0.02), _reply(cost=0.03)])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(quality_analyzer, "llm_call_with_usage", lambda *a, **k: next(replies))
        analyzer.analyze(["Q1?", "Q2?"], "oneTBB")
    assert analyzer.spend.calls == 2
    assert analyzer.spend.usd == pytest.approx(0.05)


def test_analyzer_checks_the_cap_before_each_call():
    cap = SpendCap(0.01, spent_usd=0.01, calls=1)
    analyzer = QuestionQualityAnalyzer(concurrency=1, cap=cap)
    from dokimi.spend import SpendCapReached

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(quality_analyzer, "llm_call_with_usage", lambda *a, **k: pytest.fail("a call was made"))
        with pytest.raises(SpendCapReached):
            analyzer.classify_question("Q?", "oneTBB")


# -- questions review -------------------------------------------------------------------------------

def test_review_dry_run_prices_one_call_per_question_and_reviewer(tmp_path, monkeypatch, capsys, no_client, priced):
    out = tmp_path / "panel.json"
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--out", str(out), "--dry-run") == 0
    text = capsys.readouterr().out
    assert "Estimate: 9 model calls" in text  # three questions x three default reviewers
    assert not out.exists()
    assert len(priced["calls"]) == 9


def test_review_dry_run_honours_limit(tmp_path, monkeypatch, capsys, no_client, priced):
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--limit", "1", "--dry-run") == 0
    assert "Estimate: 3 model calls" in capsys.readouterr().out


def test_review_dry_run_reports_both_cap_stop_exit_codes(tmp_path, monkeypatch, capsys, no_client, priced):
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--dry-run", "--max-usd", "5") == 0
    text = capsys.readouterr().out
    assert "exits 3 with saved reviews" in text
    assert "exits 1 before any review is saved" in text


def test_review_max_usd_refuses_before_any_client(tmp_path, monkeypatch, capsys, no_client, priced):
    priced["price"] = 1.0  # nine calls, $9.00, over a $5 cap
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "5") == 3
    assert "no call was made" in capsys.readouterr().err


@pytest.mark.parametrize("existing_report", [False, True])
def test_review_stop_before_checkpoint_exits_1(tmp_path, monkeypatch, capsys, priced, existing_report):
    priced["price"] = 0.001
    out = tmp_path / "panel.json"
    if existing_report:
        out.write_text("old report", encoding="utf-8")
    calls: list[str] = []

    def metered(prompt, **_kw):
        calls.append(prompt)
        return _reply(cost=0.02)

    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage", metered)
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "0.03", "--concurrency", "1", "--out", str(out)) == 1
    assert len(calls) == 2
    err = capsys.readouterr().err
    assert "no complete review was saved before the stop" in err
    if existing_report:
        assert out.read_text(encoding="utf-8") == "old report"
    else:
        assert not out.exists()


def test_review_stop_after_one_checkpoint_exits_3(tmp_path, monkeypatch, capsys, priced):
    priced["price"] = 0.001
    out = tmp_path / "panel.json"
    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage", lambda *a, **k: _reply(cost=0.02))
    assert _cli(monkeypatch, "eval", "questions", "review", "--questions", str(_questions(tmp_path)),
                "--product", "oneTBB", "--max-usd", "0.05", "--concurrency", "1", "--out", str(out)) == 3
    assert f"reviews made before the stop are in {out}" in capsys.readouterr().err
    report = json.loads(out.read_text(encoding="utf-8"))
    assert (report["total"], report["planned"]) == (1, 3)


@pytest.mark.parametrize("action", ["analyze", "review"])
def test_questions_dry_run_warns_when_the_model_generated_the_questions(tmp_path, monkeypatch, capsys,
                                                                        no_client, priced, action):
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS, "model": "gpt-4o", "provider": "openai"}),
                         encoding="utf-8")
    assert _cli(monkeypatch, "eval", "questions", action, "--questions", str(questions), "--product", "oneTBB",
                "--model", "openai/gpt-4o", "--dry-run") == 0
    assert "generator model equals reviewer model" in capsys.readouterr().err


def test_reviewer_counts_each_vote_into_its_spend():
    reviewer = QuestionPanelReviewer(reviewers=["domain_expert"], concurrency=1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(panel_reviewer, "llm_call_with_usage", lambda *a, **k: _reply(cost=0.02))
        reviewer.review_questions(["Q1?", "Q2?"], "oneTBB")
    assert reviewer.spend.calls == 2
    assert reviewer.spend.usd == pytest.approx(0.04)
