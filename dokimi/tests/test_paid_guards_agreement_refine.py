# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval judge agreement` and `eval questions refine`: --dry-run prices the paid calls and builds no judge or client;
--max-usd refuses an over-cap plan before its first call. The plan's prompts are the run's prompts.

Part of #94 (spend: paid-guards slice 6).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.eval.judge import Judge
from dokimi.questions import refiner as refiner_mod
from dokimi.questions.refiner import GapFiller, QuestionRefiner

LONG = "Use parallel_for to split the loop across the worker threads, then join them. " * 30
QUESTIONS = {"questions": [{"question": "How do I create a task group?", "difficulty": "beginner"}]}


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


@pytest.fixture
def no_judge(monkeypatch):
    """Building a judge (and with it a model client) fails the test: a plan must build none."""

    def refuse(*_a, **_k):
        raise AssertionError("a judge or model client was built")

    monkeypatch.setattr(Judge, "__init__", refuse)


@pytest.fixture
def no_llm_call(monkeypatch):
    """A refine plan makes no gap-fill call: the refiner's model call fails the test if reached."""

    def refuse(*_a, **_k):
        raise AssertionError("a gap-fill model call was made")

    monkeypatch.setattr(refiner_mod, "llm_call", refuse)


def _arms_file(tmp_path, n: int = 3, *, stored: bool = False):
    """Answers in the `arms` shape `eval judge agreement` reads: two arms per question, so 2n judge calls per judge."""
    path = tmp_path / "arms.json"
    rows = [
        {"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
         "arms": {"baseline": {"answer": LONG + str(i)}, "skill": {"answer": LONG + "more " + str(i)}}}
        for i in range(n)
    ]
    evaluations = [{"question_id": r["question_id"], "scores": {"baseline": {"aggregate": 50}, "skill": {
        "aggregate": 90}}} for r in rows]
    path.write_text(json.dumps({"answers": rows, "evaluations": evaluations} if stored else rows), encoding="utf-8")
    return str(path)


def _ask_only_file(tmp_path):
    """One question whose expected outcome is ask: agreement scores no answer of it."""
    path = tmp_path / "ask.json"
    path.write_text(json.dumps([{"question_id": "Q0", "question_text": "How do I split loop 0?",
                                 "expected_outcome": "ask",
                                 "arms": {"baseline": {"answer": "a"}, "skill": {"answer": "b"}}}]),
                    encoding="utf-8")
    return str(path)


def _questions_file(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps(QUESTIONS), encoding="utf-8")
    return str(path)


# ── eval judge agreement ──────────────────────────────────────────────────────


def test_agreement_dry_run_counts_the_calls_the_run_makes(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    out = tmp_path / "cj.json"
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-x",
            "--out", str(out)]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "eval judge agreement, 1 judge(s) (openai/gpt-x) x 1 grounding pass(es)" in dry
    assert "Estimate: 6 model calls" in dry  # 3 questions x 2 arms
    assert provider_calls.calls == []
    assert not out.exists()


def test_agreement_real_run_makes_the_calls_the_plan_priced(provider_calls, tmp_path, monkeypatch):
    out = tmp_path / "cj.json"
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-4o-mini",
            "--out", str(out)]
    assert _cli(monkeypatch, *argv, "--max-usd", "1000") == 0  # a model with a list price: the cap is enforced
    assert len(provider_calls.calls) == 6  # the real run makes the calls the plan priced
    assert out.exists()


def test_agreement_over_cap_is_refused_before_the_first_call(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    out = tmp_path / "cj.json"
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-x",
            "--out", str(out), "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []
    assert "no call was made" in capsys.readouterr().err
    assert not out.exists()


def test_agreement_dry_run_without_a_judge_makes_no_call(provider_calls, tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path, stored=True), "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    assert "no --judge, so no model call" in capsys.readouterr().out
    assert provider_calls.calls == []


def test_agreement_with_only_ask_rows_makes_no_call_under_a_cap(provider_calls, tmp_path, monkeypatch):
    """No judge scores anything, so the run under --max-usd makes no call at all, not even the sampling probe."""
    checklist = tmp_path / "ck.json"
    checklist.write_text(json.dumps({"questions": [{"question_id": "Q0", "arms": {
        "baseline": {"coverage": 0.5}, "skill": {"coverage": 0.9}}}]}), encoding="utf-8")
    argv = ["eval", "judge", "agreement", "--answers", _ask_only_file(tmp_path), "--checklist", str(checklist),
            "--judge", "openai/gpt-4o-mini", "--judge-temperature", "0", "--max-usd", "0.000000001",
            "--out", str(tmp_path / "cj.json")]
    assert _cli(monkeypatch, *argv) == 0
    assert provider_calls.calls == []


@pytest.mark.parametrize("ask_only", [False, True])
def test_agreement_dry_run_refuses_what_the_run_refuses(provider_calls, tmp_path, monkeypatch, capsys, ask_only):
    """Nothing to compare (no stored scores, no file measure, no judge that scores a row): exit 2 like the run."""
    answers = _ask_only_file(tmp_path) if ask_only else _arms_file(tmp_path)
    judge = ["--judge", "openai/gpt-x"] if ask_only else []
    for mode in (["--dry-run"], ["--out", str(tmp_path / "cj.json")]):
        assert _cli(monkeypatch, "eval", "judge", "agreement", "--answers", answers, *judge, *mode) == 2
        assert "nothing to compare" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_agreement_dry_run_refuses_a_bad_judge_spec_before_pricing(provider_calls, tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "not-a-spec", "--dry-run"]
    assert _cli(monkeypatch, *argv) == 2
    assert "must be provider/model" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_agreement_dry_run_counts_the_sampling_probe_of_each_judge(provider_calls, no_judge, tmp_path, monkeypatch,
                                                                   capsys):
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-x",
            "--judge-temperature", "0.0", "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    assert "Estimate: 7 model calls" in capsys.readouterr().out  # 6 judge calls and the one probe
    assert provider_calls.calls == []


def test_agreement_plan_prompts_match_judge_prompt_for_each_answer(tmp_path):
    from dokimi.eval.judge import judge_prompt
    from dokimi.eval.judge_plan import agreement_prompts
    from dokimi.eval.judge_context import JudgeContextStore
    from dokimi.records import read

    data = json.loads(Path(_arms_file(tmp_path)).read_text(encoding="utf-8"))
    records = list(read(data, source="a", section="answers").records)
    truth = {"Q0": "parallel_for splits the range"}
    prompts = agreement_prompts(records, library="lib", groundings=[None, truth], store=JudgeContextStore())
    assert len(prompts) == 2 * 6  # two passes over six answers
    assert prompts[0] == judge_prompt("lib", "How do I split loop 0?", LONG + "0", "(No documentation retrieved)")
    assert any("parallel_for splits the range" in p for p in prompts[6:])  # the grounded pass


def test_agreement_run_sends_the_judge_prompts_the_plan_counted(provider_calls, tmp_path, monkeypatch):
    """The real run, not the plan: the prompts the judge client is sent are the `judge_prompt` text of each answer."""
    from dokimi import llm
    from dokimi.eval.judge import judge_prompt
    from tests.provider_calls import ProviderCalls

    sent: list[str] = []
    original = ProviderCalls.__call__

    def capture(self, request):
        sent.append(llm.prompt_text(request))
        return original(self, request)

    monkeypatch.setattr(ProviderCalls, "__call__", capture)
    out = tmp_path / "cj.json"
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-4o-mini",
            "--out", str(out), "--max-usd", "1000"]
    assert _cli(monkeypatch, *argv) == 0
    expected = []
    for i in range(3):
        question = f"How do I split loop {i}?"
        for answer in (LONG + str(i), LONG + "more " + str(i)):  # the baseline and the skill arm
            expected.append(judge_prompt("the library", question, answer, "(No documentation retrieved)"))
    assert sorted(sent) == sorted(expected)


def test_agreement_dry_run_over_cap_prices_and_exits_0_without_a_call(provider_calls, no_judge, tmp_path, monkeypatch,
                                                                      capsys):
    argv = ["eval", "judge", "agreement", "--answers", _arms_file(tmp_path), "--judge", "openai/gpt-x",
            "--dry-run", "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 0  # a dry run reports what the real run would be refused for
    assert "Real run: refused before the first call" in capsys.readouterr().out
    assert provider_calls.calls == []


# ── eval questions refine ─────────────────────────────────────────────────────


def test_refine_dry_run_prices_the_gap_fill_and_writes_nothing(provider_calls, no_llm_call, tmp_path, monkeypatch,
                                                               capsys):
    out = tmp_path / "refined.json"
    argv = ["eval", "questions", "refine", "--questions", _questions_file(tmp_path), "--product", "lib",
            "--fill-gaps", "--out", str(out), "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    text = capsys.readouterr().out
    assert "gap-fill call(s) for" in text and "Estimate:" in text
    assert "Dry run: no model was called and nothing was written" in text
    assert provider_calls.calls == []
    assert not out.exists()


def test_refine_gap_fill_prompts_are_the_prompts_the_run_sends(monkeypatch):
    sent = []
    monkeypatch.setattr(refiner_mod, "llm_call", lambda prompt, **_: sent.append(prompt) or "[]")
    raw = QUESTIONS["questions"]
    filler = GapFiller("lib", model="m", provider="openai")
    refiner = QuestionRefiner(library_name="lib", gap_filler=filler)
    report, gaps = QuestionRefiner(library_name="lib").clean(raw)
    planned = [filler.prompt_for(report.questions, level, count) for level, count in gaps.items()]
    refiner.refine(raw)
    assert planned and sent == planned


def test_refine_plan_prices_each_gap_reply_by_the_questions_that_level_asks_for(monkeypatch):
    """The gap-fill reply is a JSON array of questions, not a judge verdict: each level's call is priced at its count."""
    from argparse import Namespace

    import dokimi.commands.questions as questions_cmd
    from dokimi.questions.refiner import GAP_FILL_REPLY_TOKENS_PER_QUESTION as PER_QUESTION

    seen = {}
    monkeypatch.setattr(questions_cmd, "stop_if_priced_plans",
                        lambda plans, **_kw: seen.update(plans=plans) or False)
    refiner = QuestionRefiner(library_name="lib")
    filler = GapFiller("lib", model="m", provider="openai")
    args = Namespace(dry_run=True, max_usd=None)
    assert questions_cmd._price_refine(args, refiner, QUESTIONS["questions"], filler, lambda _qs: None) is False
    # one beginner question of the default target of 10 per level: 9 beginner, 10 intermediate, 10 advanced gaps
    assert sorted(plan[4] for plan in seen["plans"]) == sorted([9 * PER_QUESTION, 10 * PER_QUESTION, 10 * PER_QUESTION])
    assert all(len(plan[2]) == 1 for plan in seen["plans"])  # one prompt per level call


def test_refine_over_cap_is_refused_before_the_first_call(provider_calls, no_llm_call, tmp_path, monkeypatch, capsys):
    out = tmp_path / "refined.json"
    argv = ["eval", "questions", "refine", "--questions", _questions_file(tmp_path), "--product", "lib",
            "--fill-gaps", "--out", str(out), "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []
    assert "no call was made" in capsys.readouterr().err
    assert not out.exists()


def test_refine_without_gap_fill_makes_no_call_under_any_cap(provider_calls, tmp_path, monkeypatch, capsys):
    out = tmp_path / "refined.json"
    argv = ["eval", "questions", "refine", "--questions", _questions_file(tmp_path), "--product", "lib",
            "--out", str(out), "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 0  # no paid call, so the cap does not refuse it
    assert "no gap fill, so no model call" in capsys.readouterr().out
    assert provider_calls.calls == []
    assert out.exists()
