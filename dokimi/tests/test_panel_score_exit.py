# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval score panel`` exit codes after lost votes (#2301; docs/quickstart.md, "Exit codes").

The command takes no ``--max-usd``, so the exit-code table cannot hold its rows: the model is faked here through
``llm.use_adapter``, as the table does.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from dokimi import caching, cli, llm
from dokimi.commands import evaluate
from dokimi.metrics.usage import UsageRecord

ROLES = ("technical_expert", "developer_advocate", "doc_reviewer")
#: The first line of each role's prompt, which tells the fake model who asks.
INTRO = {"technical_expert": "STRICT TECHNICAL EXPERT", "developer_advocate": "DEVELOPER ADVOCATE",
         "doc_reviewer": "DOCUMENTATION QUALITY REVIEWER"}
SCORES = json.dumps({"correctness": 70, "completeness": 70, "specificity": 70, "code_quality": 70,
                     "actionability": 70})

#: (model, role, answer text) -> True when that vote is lost.
Lost = Callable[[str, str, str], bool]


def _fake(lost: Lost, how: str) -> Callable[[llm.Request], llm.Reply]:
    def reply(request: llm.Request) -> llm.Reply:
        prompt = llm.prompt_text(request)
        role = next(r for r, intro in INTRO.items() if intro in prompt)
        answer = re.search(r"Answer: (answer-\w+)", prompt)
        assert answer, prompt
        text = SCORES
        if lost(request.model, role, answer.group(1)):
            if how == "raise":
                raise RuntimeError("boom")
            text = "no scores here"
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0,
                            model=request.model, provider=request.provider)
        return llm.Reply(text=text, usage=usage, finish_reason="stop")

    return reply


def _answers(tmp: Path, questions: int, unanswered: tuple[int, ...] = (), both: bool = False) -> Path:
    """``questions`` rows with the context answer, and with ``both`` a baseline ``answer-<i>b`` too.

    The context answer of a row of ``unanswered`` is empty."""
    path = tmp / "answers.json"
    rows = [{"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
             "with_docs": {"answer": "" if i in unanswered else f"answer-{i}"}} for i in range(questions)]
    if both:
        for i, row in enumerate(rows):
            row["without_docs"] = {"answer": f"answer-{i}b"}
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _stable(path: Path) -> dict[str, Any]:
    """The report without what differs between two runs: its times and ids, and the order the votes came in."""
    report = json.loads(path.read_text(encoding="utf-8"))
    for key in ("evaluated_at", "run", "judge_metrics"):
        report.pop(key, None)
    for row in report["evaluations"]:
        for condition in ("with_docs", "without_docs"):
            if row[condition]:
                row[condition]["votes"].sort(key=lambda v: json.dumps(v, sort_keys=True))
    return report


def _run(tmp: Path, monkeypatch, capsys, lost: Lost, *flags: str, questions: int = 1,
         unanswered: tuple[int, ...] = (), how: str = "raise",
         both: bool = False) -> tuple[int, list[str], dict[str, Any], Path]:
    """Run the command: its exit code, the lines it adds to stderr, the report and its path.

    It runs a second time with the exit check switched off, and the two reports must hold the same."""
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    answers = _answers(tmp, questions, unanswered, both)

    def once(out: Path) -> tuple[int, str, str]:
        monkeypatch.setattr("sys.argv", ["dokimi", "eval", "score", "panel", "--product", "oneTBB", "--answers",
                                         str(answers), "--out", str(out), *flags])
        code: Any = 0
        with llm.use_adapter(_fake(lost, how)):
            try:
                cli.main()
            except SystemExit as stop:
                code = stop.code
        streams = capsys.readouterr()
        return code, streams.out, streams.err

    out = tmp / "panel.json"
    code, printed, err = once(out)
    assert f"Saved to {out}" in printed
    with monkeypatch.context() as patch:
        patch.setattr(evaluate, "panel_lost_exit", lambda *_: None)
        plain = tmp / "plain.json"
        assert once(plain)[0] == 0
    report = _stable(out)
    assert report == _stable(plain), "the exit changes nothing in the saved report"
    said = [line for line in err.splitlines() if line.startswith(("Error:", "Warning: ")) or "exits 1" in line]
    return code, said, report, out


def _none(_model: str, _role: str, _answer: str) -> bool:
    return False


def _all(_model: str, _role: str, _answer: str) -> bool:
    return True


def _unjudged(count: str, out: Path) -> str:
    return f"{count} question(s) got no verdict; the result is in {out}, so this exits 1"


def _dead(role: str, answers: int, error: str = "boom", model: str = "claude-sonnet-5-5") -> str:
    return f"Error: {role} (anthropic/{model}) scored none of its {answers} answers, first error: {error}"


def _warning(count: str, out: Path) -> str:
    return f"Warning: {count} panel vote(s) lost; every question kept its quorum; the result is in {out}"


MODEL = ("--model", "anthropic/claude-sonnet-5-5")


def test_every_call_failing_exits_1_naming_the_questions_and_each_panelist(tmp_path, monkeypatch, capsys):
    code, said, report, out = _run(tmp_path, monkeypatch, capsys, _all, *MODEL, questions=2)

    assert code == 1
    assert said == [*(_dead(role, 2) for role in ROLES), _unjudged("all 2", out)]
    votes = report["evaluations"][0]["with_docs"]["votes"]
    assert [set(v) for v in votes] == [{"role", "model", "aggregate", "scores", "reasoning", "error"}] * 3


@pytest.mark.parametrize("how", ["raise", "unparsed"])
def test_one_answer_below_its_quorum_exits_1_counting_that_question_only(how, tmp_path, monkeypatch, capsys):
    def lost(_model: str, role: str, answer: str) -> bool:
        return answer == "answer-1" and role != "doc_reviewer"

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, lost, *MODEL, questions=3, how=how)

    assert code == 1
    assert said == [_unjudged("1 of 3", out)]


def test_a_question_counts_once_and_lost_votes_count_over_both_conditions(tmp_path, monkeypatch, capsys):
    def below(_model: str, role: str, answer: str) -> bool:  # Q0 loses its quorum in both conditions, Q1 in one
        return answer in ("answer-0", "answer-0b", "answer-1") and role != "doc_reviewer"

    def kept(_model: str, role: str, answer: str) -> bool:
        return answer in ("answer-0", "answer-0b", "answer-1b") and role == "doc_reviewer"

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, below, *MODEL, questions=3, both=True)

    assert (code, said) == (1, [_unjudged("2 of 3", out)])

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, kept, *MODEL, questions=3, both=True)

    assert (code, said) == (0, [_warning("3 of 18", out)])


def test_a_panelist_with_no_vote_exits_1_while_every_question_keeps_its_quorum(tmp_path, monkeypatch, capsys):
    def lost(_model: str, role: str, _answer: str) -> bool:
        return role == "developer_advocate"

    code, said, _report, _out = _run(tmp_path, monkeypatch, capsys, lost, *MODEL, questions=2)

    assert code == 1
    assert said == [_dead("developer_advocate", 2)]


@pytest.mark.parametrize("roles, count", [("technical_expert,doc_reviewer", "1 of 2"), ("technical_expert", "1 of 2")])
def test_one_lost_vote_in_a_panel_of_two_or_one_leaves_no_quorum_and_exits_1(roles, count, tmp_path, monkeypatch,
                                                                            capsys):
    def lost(_model: str, role: str, answer: str) -> bool:
        return (role, answer) == ("technical_expert", "answer-0")

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, lost, "--roles", roles, *MODEL, questions=2)

    assert code == 1
    assert said == [_unjudged(count, out)]


def test_one_lost_vote_on_a_run_of_one_answer_leaves_its_panelist_with_none_and_exits_1(tmp_path, monkeypatch, capsys):
    def lost(_model: str, role: str, _answer: str) -> bool:
        return role == "doc_reviewer"

    code, said, _report, _out = _run(tmp_path, monkeypatch, capsys, lost, *MODEL)

    assert code == 1
    assert said == [_dead("doc_reviewer", 1)]


@pytest.mark.parametrize("dead_model, models", [
    ("claude-haiku-5-5", ("claude-sonnet-5-5", "claude-haiku-5-5")),
    ("claude-sonnet-5-5", ("claude-sonnet-5-5", "claude-sonnet-5-5")),  # the same role and model twice
])
def test_a_healthy_panelist_does_not_hide_a_dead_one_of_the_same_role(dead_model, models, tmp_path, monkeypatch,
                                                                     capsys):
    seen: list[str] = []

    def lost(model: str, role: str, answer: str) -> bool:
        if role != "technical_expert":
            return False
        if models[0] != models[1]:
            return dead_model in model
        seen.append(answer)  # two identical panelists: one of their two calls on each answer fails
        return seen.count(answer) % 2 == 1

    configs = ",".join([*(f"technical_expert:{m}:anthropic" for m in models), "doc_reviewer:claude-sonnet-5-5:anthropic"])
    code, said, _report, _out = _run(tmp_path, monkeypatch, capsys, lost, "--judge-configs", configs,
                                    "--concurrency", "1")

    assert (code, said) == (1, [_dead("technical_expert", 1, model=dead_model)])


@pytest.mark.parametrize("how", ["raise", "unparsed"])
def test_a_lost_vote_with_every_quorum_kept_and_every_panelist_voting_exits_0_with_the_count(how, tmp_path,
                                                                                           monkeypatch, capsys):
    def lost(_model: str, role: str, answer: str) -> bool:
        return (role, answer) == ("doc_reviewer", "answer-1")

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, lost, *MODEL, questions=3, how=how)

    assert code == 0
    assert said == [_warning("1 of 9", out)]


def test_a_run_that_lost_no_vote_exits_0_with_no_line(tmp_path, monkeypatch, capsys):
    code, said, _report, _out = _run(tmp_path, monkeypatch, capsys, _none, *MODEL, questions=2)

    assert (code, said) == (0, [])


def test_a_record_with_no_answer_is_no_lost_vote_and_no_judged_question(tmp_path, monkeypatch, capsys):
    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, _all, "--roles", "doc_reviewer", *MODEL,
                                   questions=2, unanswered=(0,))

    assert (code, said) == (1, [_dead("doc_reviewer", 1), _unjudged("all 1", out)])


def test_a_run_of_records_with_no_answer_exits_0(tmp_path, monkeypatch, capsys):
    code, said, _report, _out = _run(tmp_path, monkeypatch, capsys, _all, *MODEL, questions=2, unanswered=(0, 1))

    assert (code, said) == (0, [])


def test_limit_counts_only_the_answers_judged(tmp_path, monkeypatch, capsys):
    def lost(_model: str, _role: str, answer: str) -> bool:
        return answer != "answer-0"

    code, said, _report, out = _run(tmp_path, monkeypatch, capsys, lost, *MODEL, "--limit", "2", questions=5)

    assert code == 1
    assert said == [_unjudged("1 of 2", out)]
