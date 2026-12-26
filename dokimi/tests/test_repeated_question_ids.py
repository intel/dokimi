# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2404: two records of one question id are refused, or named, by every reader that would keep one of them.

The rule is ``docs/benchmarking-and-comparison.md``, "Two rows with one question id".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import cli

PLANS = [[], ["--dry-run"], ["--max-usd", "1000"]]
BOTH = ("baseline", "skill")
SCORE = json.dumps({"reasoning": "r", **dict.fromkeys(
    ("correctness", "completeness", "specificity", "code_quality", "actionability", "aggregate"), 80)})


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _write(name: str, doc: object) -> str:
    Path(name).write_text(json.dumps(doc), encoding="utf-8")
    return name


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _answers(*rows: tuple, outcome: str | None = None) -> str:
    """An answers file of ``(question_id, arms)`` rows; each answer differs from every other."""
    return _write("answers.json", {"answers": [
        {"question_id": qid, "question_text": "How?", **({"expected_outcome": outcome} if outcome else {}),
         "arms": {arm: {"answer": f"{arm} {i}"} for arm in arms}}
        for i, (qid, arms) in enumerate(rows)]})


#: (rows, the id the message names, the rows it names)
SHAPES = {
    "one string twice": ([("q1", BOTH), ("q1", BOTH)], "'q1'", "0, 1"),
    "an integer and its string": ([(1, BOTH), ("1", BOTH)], "'1'", "0, 1"),
    "rows apart": ([("q1", BOTH), ("q2", BOTH), ("q1", BOTH)], "'q1'", "0, 2"),
    "three rows": ([("q1", BOTH), ("q1", BOTH), ("q1", BOTH)], "'q1'", "0, 1, 2"),
}
READ = {
    "distinct ids": [("q1", BOTH), ("q2", BOTH)],
    "a string that reads as a float beside an integer": [(1, BOTH), ("1.0", BOTH)],
}
#: Rows of one id that hold different answers to keep: pairwise keys by arm but the baseline, the re-scoring judge by every arm.
DIFFERENT_ARMS = {"eval score pairwise": [("q1", BOTH), ("q1", ("baseline", "other"))],
                  "eval judge agreement": [("q1", BOTH), ("q1", ("other",))]}
PAID = {
    "eval score pairwise": (["eval", "score", "pairwise", "--judge", "openai/gpt-4o-mini", "--out", "out.json"], "A"),
    "eval judge agreement": (["eval", "judge", "agreement", "--judge", "openai/gpt-4o-mini", "--out", "out.json"], SCORE),
}


@pytest.mark.parametrize("plan", PLANS, ids=["run", "dry run", "capped"])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("command", PAID)
def test_two_answers_for_one_id_and_arm_are_refused_before_any_call(provider_calls, monkeypatch, capsys,
                                                                    command, shape, plan):
    """docs/benchmarking-and-comparison.md: exit 2 naming the flag, file, id and rows, before any call."""
    rows, named, at = SHAPES[shape]
    answers = _answers(*rows)
    assert _cli(monkeypatch, *PAID[command][0], "--answers", answers, *plan) == 2
    arm = "skill" if command == "eval score pairwise" else "baseline"
    assert (f"Error: --answers {answers}: question id {named} is repeated for arm '{arm}' in rows {at}; "
            "only one would be kept") in capsys.readouterr().err
    assert provider_calls.calls == []
    assert not Path("out.json").exists()


@pytest.mark.parametrize("command", PAID)
def test_a_float_id_beside_its_integer_is_refused_as_a_float(provider_calls, monkeypatch, capsys, command):
    """docs/benchmarking-and-comparison.md: a reader of arm answers rejects a float id before the repeat rule."""
    answers = _answers((1, BOTH), (1.0, BOTH))
    assert _cli(monkeypatch, *PAID[command][0], "--answers", answers) == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err
    assert provider_calls.calls == []


@pytest.mark.parametrize("shape", READ)
@pytest.mark.parametrize("command", PAID)
def test_rows_that_hide_nothing_are_judged(provider_calls, monkeypatch, command, shape):
    """docs/benchmarking-and-comparison.md: distinct ids and ``"1.0"`` beside ``1`` are different ids."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 8)
    assert _cli(monkeypatch, *argv, "--answers", _answers(*READ[shape])) == 0
    assert Path("out.json").exists()


@pytest.mark.parametrize("command", PAID)
def test_rows_of_one_id_over_different_arms_are_judged(provider_calls, monkeypatch, command):
    """docs/benchmarking-and-comparison.md: two rows of one id that answer different arms are read."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 8)
    assert _cli(monkeypatch, *argv, "--answers", _answers(*DIFFERENT_ARMS[command])) == 0
    assert len(provider_calls.calls) == (4 if command == "eval score pairwise" else 3)


@pytest.mark.parametrize(("command", "extra"), [("eval score pairwise", ("q1", ("skill",))),
                                                ("eval judge agreement", ("q1", ()))],
                         ids=["no baseline answer to compare with", "no answer to score"])
def test_a_repeated_row_the_command_would_not_judge_is_not_refused(provider_calls, monkeypatch, command, extra):
    """docs/benchmarking-and-comparison.md: rows the command would not judge hide nothing."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 4)
    assert _cli(monkeypatch, *argv, "--answers", _answers(("q1", BOTH), extra)) == 0


def test_repeated_ask_rows_hide_nothing_from_judge_agreement(provider_calls, monkeypatch):
    """docs/benchmarking-and-comparison.md: an ask row is not judged by `eval judge agreement`."""
    Path("answers.json").write_text(json.dumps({"answers": [
        {"question_id": "q1", "question_text": "How?", "arms": {a: {"answer": a} for a in BOTH}},
        *[{"question_id": "q1", "question_text": "Which?", "expected_outcome": "ask",
           "arms": {a: {"answer": a} for a in BOTH}} for _ in range(2)]]}), encoding="utf-8")
    provider_calls.push(SCORE, SCORE)
    assert _cli(monkeypatch, *PAID["eval judge agreement"][0], "--answers", "answers.json") == 0
    assert len(provider_calls.calls) == 2
