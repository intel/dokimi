# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval questions analyze|review` exit 1 after failed model calls, with and without --json (#94 Z5).

The saved report keeps the failed calls and the run exits 1 whichever output mode it ran in: before this, only the
--json path set the exit, so the same run exited 0 without it. A run whose calls all succeed exits 0 in both modes.
"""

from __future__ import annotations

import json

import pytest

from dokimi import cli
from dokimi.metrics.usage import UsageRecord
from dokimi.questions import panel_reviewer, quality_analyzer

QUESTIONS = ["What is oneTBB?", "How to use parallel_for?", "Explain task_arena internals"]
STATUS = {"none": "complete", "one": "partial", "all": "failed"}
ROLES = {"DOMAIN EXPERT": "domain_expert", "USER ADVOCATE": "user_advocate", "QA ENGINEER": "qa_engineer"}
DIMS = {
    "domain_expert": {"technical_accuracy": 80, "relevance": 80, "depth": 70},
    "user_advocate": {"realism": 75, "clarity": 85, "usefulness": 80},
    "qa_engineer": {"evaluability": 90, "answerability": 85, "specificity": 80},
}


def _cli(monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
        code = 0
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _questions(tmp_path) -> str:
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    return str(path)


def _fake_model(monkeypatch, module, failing: str, reply_for):
    """Every call goes through ``module.llm_call_with_usage``: ``none`` answers all, ``one`` raises on the first
    call, ``all`` raises on every call. ``reply_for(prompt)`` is the reply of a call that succeeds."""
    calls: list[str] = []

    def fake(prompt, **_kw):
        calls.append(prompt)
        if failing == "all" or (failing == "one" and len(calls) == 1):
            raise RuntimeError("the provider broke")
        return reply_for(prompt), UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=None)

    monkeypatch.setattr(module, "llm_call_with_usage", fake)


def _classification(_prompt: str) -> str:
    return json.dumps({"difficulty": "beginner", "trivial": False, "reason": "test"})


def _review(prompt: str) -> str:
    role = next(name for heading, name in ROLES.items() if heading in prompt)
    return json.dumps({"reasoning": "ok", "flags": [], **DIMS[role]})


CASES = {
    "analyze": (quality_analyzer, _classification, len(QUESTIONS)),
    "review": (panel_reviewer, _review, len(QUESTIONS) * len(panel_reviewer.DEFAULT_REVIEWERS)),
}


@pytest.mark.parametrize("json_mode", [False, True], ids=["human", "json"])
@pytest.mark.parametrize("failing", ["none", "one", "all"])
@pytest.mark.parametrize("leaf", ["analyze", "review"])
def test_failed_calls_exit_1_in_both_output_modes(tmp_path, monkeypatch, capsys, leaf, failing, json_mode):
    module, reply_for, total_calls = CASES[leaf]
    _fake_model(monkeypatch, module, failing, reply_for)
    out = tmp_path / "report.json"
    argv = ["eval", "questions", leaf, "--questions", _questions(tmp_path), "--product", "oneTBB",
            "--concurrency", "1", "--out", str(out)]
    if json_mode:
        argv.append("--json")

    code, stdout, stderr = _cli(monkeypatch, capsys, *argv)

    expected_failed = {"none": 0, "one": 1, "all": total_calls}[failing]
    assert code == (0 if failing == "none" else 1)
    assert out.exists(), "the report is saved whether or not calls failed"
    if json_mode:
        doc = json.loads(stdout)
        assert doc["status"] == STATUS[failing]
        assert doc["data"]["failed_calls"] == expected_failed
        assert doc["kind"] == f"eval questions {leaf}"
        assert "model calls failed" not in stderr  # the human line is for the human mode only
    else:
        assert ("model calls failed" in stderr) == (failing != "none")
        if failing != "none":
            assert f"{expected_failed} of {total_calls} model calls failed" in stderr


@pytest.mark.parametrize("json_mode", [False, True], ids=["human", "json"])
def test_review_counts_the_default_reviewers_when_the_list_parses_empty(tmp_path, monkeypatch, capsys, json_mode):
    """`--reviewers ' , '` parses to no reviewer, so the panel runs its three defaults: the failed-call count is
    the calls made (9 of 9 here), not the configured list's length (3 of 0 before)."""
    _fake_model(monkeypatch, panel_reviewer, "all", _review)
    out = tmp_path / "report.json"
    argv = ["eval", "questions", "review", "--questions", _questions(tmp_path), "--product", "oneTBB",
            "--concurrency", "1", "--out", str(out), "--reviewers", " , "]
    if json_mode:
        argv.append("--json")

    code, stdout, stderr = _cli(monkeypatch, capsys, *argv)

    total_calls = len(QUESTIONS) * len(panel_reviewer.DEFAULT_REVIEWERS)
    assert code == 1
    if json_mode:
        assert json.loads(stdout)["data"]["failed_calls"] == total_calls
    else:
        assert f"{total_calls} of {total_calls} model calls failed" in stderr
        assert f"→ {total_calls} LLM calls" in stdout
        assert "Reviewers: domain_expert, user_advocate, qa_engineer" in stdout
