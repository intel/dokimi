# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval score checklist` and `eval score pairwise`: --dry-run prices the judge calls and builds no judge or client;
--max-usd refuses an over-cap plan before its first call. The plan's prompts are the run's prompts.

Part of #94 (spend: paid-guards slice 7).
"""

from __future__ import annotations

import json

import pytest

from dokimi import cli
from dokimi.commands.judge_reliability import _load_answers, _load_points
from dokimi.eval.checklist import run_checklist
from dokimi.eval.judge import Judge
from dokimi.eval.judge_plan import checklist_prompts, pairwise_prompts
from dokimi.eval.pairwise import PairwiseJudge, run_arm_pairwise

LONG = "Use parallel_for to split the loop across the worker threads, then join them. " * 30
LIBRARY = "oneTBB"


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


def _answers_file(tmp_path, n: int = 3):
    """Answers in the arms shape: a baseline and a skill arm per question, so checklist checks 2n answers."""
    path = tmp_path / "arms.json"
    rows = [
        {"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
         "arms": {"baseline": {"answer": LONG + str(i)}, "skill": {"answer": LONG + "more " + str(i)}}}
        for i in range(n)
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")
    return str(path)


def _points_file(tmp_path, n: int = 3):
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"questions": [
        {"id": f"Q{i}", "text": f"How do I split loop {i}?", "expected_topics": ["parallel_for", "join the workers"]}
        for i in range(n)]}), encoding="utf-8")
    return str(path)


# ── eval score checklist ──────────────────────────────────────────────────────


def test_checklist_dry_run_counts_the_calls_the_run_makes(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    out = tmp_path / "ck_out.json"
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", _points_file(tmp_path),
            "--judge", "openai/gpt-x", "--out", str(out)]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "eval score checklist, openai/gpt-x: 24 judge call(s)" in dry  # 3 questions x 2 arms x 2 points x 2 polarities
    assert "Estimate: 24 model calls" in dry
    assert provider_calls.calls == []
    assert not out.exists()


def test_checklist_dry_run_prices_the_sampling_probe(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", _points_file(tmp_path),
            "--judge", "openai/gpt-x", "--judge-temperature", "0.7"]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    assert "Estimate: 25 model calls" in capsys.readouterr().out  # the 24 checks and one sampling probe
    assert provider_calls.calls == []


def test_checklist_over_cap_is_refused_before_the_first_call(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    out = tmp_path / "ck_out.json"
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", _points_file(tmp_path),
            "--judge", "openai/gpt-4o-mini", "--out", str(out), "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []
    assert "exceeds the cap" in capsys.readouterr().err  # priced, then over the cap: not the no-list-price refusal

    assert not out.exists()


def test_checklist_plan_prompts_are_the_runs_prompts(tmp_path):
    """The plan's prompts are the prompts `run_checklist` sends, in the same order."""
    _, records = _load_answers(_answers_file(tmp_path))
    points, asks = _load_points(_points_file(tmp_path))
    sent: list[str] = []

    def ask(prompt, draw=0, cache_if=None):
        sent.append(prompt)
        return "YES"

    run_checklist(records, points, ask, judge="test", asks=asks)
    assert sent == checklist_prompts(records, points, asks=asks)
    assert len(sent) == 24


def test_checklist_dry_run_refuses_a_rejected_temperature_as_the_run_does(provider_calls, no_judge, tmp_path,
                                                                        monkeypatch, capsys):
    """A sampling setting the provider rejects is an input refusal (exit 2) with no call, dry run or not."""
    monkeypatch.setattr("dokimi.llm.sampling_refusals", lambda *_a, **_k: {"temperature": "unsupported"})
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", _points_file(tmp_path),
            "--judge", "openai/gpt-x", "--judge-temperature", "0.7"]
    assert _cli(monkeypatch, *argv, "--dry-run") == 2
    assert "--judge-temperature 0.7 is rejected" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_checklist_real_run_is_not_refused_under_a_cap(provider_calls, tmp_path, monkeypatch):
    out = tmp_path / "ck_out.json"
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", _points_file(tmp_path),
            "--judge", "openai/gpt-4o-mini", "--out", str(out), "--max-usd", "1000"]
    provider_calls.push(*["YES"] * 24)  # a reply the run can use: one with no usable reply exits 1
    assert _cli(monkeypatch, *argv) == 0
    assert provider_calls.calls  # the real run makes its calls once the cap has passed
    assert out.exists()


# ── two answers rows for one question id and arm (#2286) ─────────────────────


def _rows_file(tmp_path, *rows: tuple) -> str:
    """An answers file of ``(question_id, {arm: answer})`` rows."""
    path = tmp_path / "rows.json"
    path.write_text(json.dumps([{"question_id": qid, "question_text": "How?",
                                 "arms": {arm: {"answer": text} for arm, text in arms.items()}}
                                for qid, arms in rows]), encoding="utf-8")
    return str(path)


def _checklist_argv(tmp_path, answers: str, qid) -> list[str]:
    """``eval score checklist`` on *answers*, with one point for the question *qid*."""
    questions = tmp_path / "one_q.json"
    questions.write_text(json.dumps({"questions": [{"id": qid, "text": "How?", "expected_topics": ["a point"]}]}),
                         encoding="utf-8")
    return ["eval", "score", "checklist", "--answers", answers, "--questions", str(questions),
            "--judge", "openai/gpt-4o-mini", "--out", str(tmp_path / "ck_out.json")]


BOTH = {"baseline": "one", "skill": "two"}


@pytest.mark.parametrize("plan", [[], ["--dry-run"], ["--max-usd", "1000"]], ids=["run", "dry run", "capped"])
@pytest.mark.parametrize(("rows", "qid", "named", "at"), [
    ([("q1", BOTH), ("q1", BOTH)], "q1", "'q1'", "0 and 1"),
    ([(1, BOTH), (2, BOTH), (1, BOTH)], 1, "'1'", "0 and 2"),
    ([(1, BOTH), (1, BOTH)], 1.0, "'1'", "0 and 1"),
], ids=["one string twice", "rows apart", "whole float in the question set"])
def test_two_answers_for_one_question_and_arm_are_refused_before_any_call(
        provider_calls, no_judge, tmp_path, monkeypatch, capsys, rows, qid, named, at, plan):
    """#2286: exit 2 naming the file, the id, the arm and the rows, where the later verdicts replaced the earlier."""
    monkeypatch.chdir(tmp_path)
    answers = _rows_file(tmp_path, *rows)
    argv = _checklist_argv(tmp_path, answers, qid)
    before = sorted(tmp_path.rglob("*"))
    assert _cli(monkeypatch, *argv, *plan) == 2
    assert (f"Error: --answers {answers}: question id {named} has two answers for arm 'baseline', "
            f"in rows {at}; only one would be kept") in capsys.readouterr().err
    assert provider_calls.calls == []
    assert sorted(tmp_path.rglob("*")) == before


def test_two_rows_of_one_id_that_answer_different_arms_are_both_read(provider_calls, tmp_path, monkeypatch):
    """#2286: nothing is lost there, so both arms are judged and reported; an empty answer is not judged."""
    answers = _rows_file(tmp_path, ("q1", {"baseline": "one", "skill": ""}), ("q1", {"skill": "two"}))
    provider_calls.push(*["YES"] * 4)
    assert _cli(monkeypatch, *_checklist_argv(tmp_path, answers, "q1")) == 0
    [row] = json.loads((tmp_path / "ck_out.json").read_text(encoding="utf-8"))["questions"]
    assert sorted(row["arms"]) == ["baseline", "skill"]
    assert len(provider_calls.calls) == 4


def test_repeated_rows_of_an_arm_the_run_leaves_out_are_read(provider_calls, tmp_path, monkeypatch):
    """#2286: `--arms` leaves `skill` out, so its two answers are never judged."""
    answers = _rows_file(tmp_path, ("q1", BOTH), ("q1", {"extra": "three", "skill": "two"}))
    provider_calls.push(*["YES"] * 4)
    assert _cli(monkeypatch, *_checklist_argv(tmp_path, answers, "q1"), "--arms", "baseline,extra") == 0
    assert len(provider_calls.calls) == 4


def test_repeated_rows_with_no_expected_points_are_skipped_not_refused(provider_calls, tmp_path, monkeypatch):
    """#2286: older files repeat the `unknown_q` fallback id; a row with no points is never judged."""
    answers = _rows_file(tmp_path, ("unknown_q", BOTH), ("unknown_q", BOTH), ("q1", BOTH))
    provider_calls.push(*["YES"] * 4)
    assert _cli(monkeypatch, *_checklist_argv(tmp_path, answers, "q1")) == 0
    assert len(provider_calls.calls) == 4


# ── eval score pairwise ───────────────────────────────────────────────────────


def _pairwise_argv(tmp_path, *extra: str, out: str = "pw_out.json") -> list[str]:
    return ["eval", "score", "pairwise", "--answers", _answers_file(tmp_path), "--judge", "openai/gpt-x",
            "--out", str(tmp_path / out), *extra]


def test_pairwise_dry_run_counts_the_calls_the_run_makes(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    assert _cli(monkeypatch, *_pairwise_argv(tmp_path), "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "eval score pairwise, openai/gpt-x: 6 judge call(s), both orders of every pair" in dry  # 3 pairs x 2 orders
    assert "Estimate: 6 model calls" in dry
    assert provider_calls.calls == []
    assert not (tmp_path / "pw_out.json").exists()


def test_pairwise_dry_run_prices_an_escalation_judge_for_every_pair(provider_calls, no_judge, tmp_path, monkeypatch,
                                                                    capsys):
    argv = _pairwise_argv(tmp_path, "--escalate-model", "gpt-y", "--escalate-provider", "openai")
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "→ openai/gpt-y" in dry and "an upper bound" in dry
    assert "Estimate: 12 model calls" in dry  # the cheap judge, then the escalation judge on every pair
    assert provider_calls.calls == []


def test_pairwise_over_cap_is_refused_before_the_first_call(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    argv = _pairwise_argv(tmp_path, "--max-usd", "0.000000001")
    argv[argv.index("openai/gpt-x")] = "openai/gpt-4o-mini"  # a model with a list price: the estimate is over the cap
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []
    assert "exceeds the cap" in capsys.readouterr().err
    assert not (tmp_path / "pw_out.json").exists()


def test_pairwise_dry_run_prices_the_sampling_probe_of_each_judge(provider_calls, no_judge, tmp_path, monkeypatch,
                                                                  capsys):
    argv = _pairwise_argv(tmp_path, "--escalate-model", "gpt-y", "--escalate-provider", "openai",
                          "--judge-temperature", "0.7")
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    assert "Estimate: 14 model calls" in capsys.readouterr().out  # 6 + probe, and 6 + probe on the escalation judge
    assert provider_calls.calls == []


def test_pairwise_dry_run_refuses_a_rejected_temperature_as_the_run_does(provider_calls, no_judge, tmp_path,
                                                                        monkeypatch, capsys):
    monkeypatch.setattr("dokimi.llm.sampling_refusals", lambda *_a, **_k: {"temperature": "unsupported"})
    argv = _pairwise_argv(tmp_path, "--judge-temperature", "0.7")
    assert _cli(monkeypatch, *argv, "--dry-run") == 2
    assert "--judge-temperature 0.7 is rejected" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_pairwise_plan_prompts_are_the_runs_prompts(tmp_path):
    """The plan's prompts are the prompts `run_arm_pairwise` sends, both orders of every pair, in the same order."""
    _, records = _load_answers(_answers_file(tmp_path))
    sent: list[str] = []

    def ask(prompt, draw=0, cache_if=None):
        sent.append(prompt)
        return "A"

    run_arm_pairwise(records, PairwiseJudge(ask=ask), label="test", library=LIBRARY, baseline_arm="baseline")
    assert sent == pairwise_prompts(records, library=LIBRARY, baseline_arm="baseline")
    assert len(sent) == 6


# ── a plan with nothing to judge is the run's input refusal ───────────────────


@pytest.mark.parametrize("plan", [["--dry-run"], ["--max-usd", "1000"]])
@pytest.mark.parametrize("select", [[], ["--arms", "no-such-arm"]])
def test_pairwise_plan_with_no_pair_is_refused_as_the_run_is(provider_calls, no_judge, tmp_path, monkeypatch, capsys,
                                                             plan, select):
    argv = _pairwise_argv(tmp_path, *select, *plan)
    if not select:  # a baseline-only answers file
        only = tmp_path / "baseline_only.json"
        only.write_text(json.dumps([{"question_id": "Q0", "question_text": "How?", "arms": {"baseline": {"answer": LONG}}}]),
                        encoding="utf-8")
        argv[argv.index("--answers") + 1] = str(only)
    assert _cli(monkeypatch, *argv) == 2
    assert "no question has both a `baseline` answer and another arm's" in capsys.readouterr().err
    assert provider_calls.calls == []


@pytest.mark.parametrize("plan", [["--dry-run"], ["--max-usd", "1000"]])
def test_checklist_plan_with_no_point_is_refused_as_the_run_is(provider_calls, no_judge, tmp_path, monkeypatch, capsys,
                                                              plan):
    other = tmp_path / "other_q.json"
    other.write_text(json.dumps({"questions": [{"id": "Q9", "text": "x?", "expected_topics": ["x"]}]}), encoding="utf-8")
    argv = ["eval", "score", "checklist", "--answers", _answers_file(tmp_path), "--questions", str(other),
            "--judge", "openai/gpt-x", *plan]
    assert _cli(monkeypatch, *argv) == 2
    assert "no question in the answers file has expected_topics" in capsys.readouterr().err
    assert provider_calls.calls == []
