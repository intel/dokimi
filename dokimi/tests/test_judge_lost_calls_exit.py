# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A judge or gap-fill leaf that saved its report after its calls were lost exits 1 (#2232, #2233).

docs/quickstart.md, "Exit codes", row 1: a model call that failed and the run went on is exit 1. The leaves are
driven through ``cli.main`` with the rows of ``tests/exit_table_rows_judges.py`` and one fake model behind
``llm.use_adapter``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import caching, cli, llm
from tests.exit_table_model import SCENARIOS, FaultModel
from tests.exit_table_rows_judges import JUDGES

ROWS = {c.name: c for c in JUDGES}
SCENARIO = {s.id: s for s in SCENARIOS}
#: leaf -> (the file it saves, its "saved" line)
SAVES = {
    "eval score pointwise": ("eval.json", "Saved evaluations to"),
    "eval score checklist": ("checklist.json", "Coverage report saved to"),
    "eval judge wording": ("wording.json", "Wording report saved to"),
    "eval questions refine": ("refined.json", "Refined questions saved to"),
}
UNUSABLE = "no verdict here"
#: the six leaves of #2233: leaf -> (the file it saves, its "saved" line)
SIX = {**SAVES, "eval score pairwise": ("pairwise.json", "Pairwise report saved to"),
       "eval judge agreement": ("agreement.json", "Cross-judge report saved to")}


#: what one lost call (the second prompt) is out of: the answers, comparisons, points, pairs or gap levels the run made
HOW_MANY = {
    "eval score pointwise": "1 of 2 answer(s) failed",
    "eval score pairwise": "1 of 2 comparison(s) failed",
    "eval score checklist": "1 of 8 point(s) got no usable reply",
    "eval judge wording": "10 of 66 pair(s) failed",
    "eval judge agreement": "openai/gpt-6.2-sol (aggregate): 1 of 4 answers unscored, first error: ",
    "eval questions refine": "1 of 3 gap-fill call(s) failed",
}


def first_prompt_unusable(row):
    """The row's own reply, except for every request that repeats the first prompt: one call lost for good, retries included."""
    first: list[str] = []

    def base(request: llm.Request) -> object:
        text = llm.prompt_text(request)
        if not first:
            first.append(text)
        return UNUSABLE if text == first[0] else row.base(request)

    return base


def run_leaf(name: str, scenario: str, tmp: Path, monkeypatch, capsys, base=None) -> tuple[int, str, str]:
    """The exit code, stdout and stderr of leaf ``name`` under one scenario of the fault model."""
    row = ROWS[name]
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))  # a retry costs no time
    monkeypatch.setattr("sys.argv", ["dokimi", *row.argv(tmp, 1000.0)])
    model = FaultModel(base or row.base, SCENARIO[scenario], row.target, row.make_reply, row.select, row.s2_from)
    code = 0
    with llm.use_adapter(model):
        try:
            cli.main()
        except SystemExit as stop:
            code = 0 if stop.code is None else stop.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.parametrize("name", SAVES)
def test_every_call_lost_saves_the_report_and_exits_1_with_one_line_on_stderr(name, tmp_path, monkeypatch, capsys):
    code, out, err = run_leaf(name, "S4", tmp_path, monkeypatch, capsys)
    saved, line = SAVES[name]

    assert code == 1
    assert (tmp_path / saved).exists(), "the report is kept"
    assert line in out, "the saved line is printed before the exit"
    last = err.strip().splitlines()[-1]
    assert last.startswith("all ") and f"the result is in {tmp_path / saved}, so this exits 1" in last


@pytest.mark.parametrize("name", SAVES)
def test_every_reply_that_does_not_parse_after_the_retries_is_a_lost_call_and_exits_1(name, tmp_path, monkeypatch,
                                                                                    capsys):
    code, out, _err = run_leaf(name, "S0", tmp_path, monkeypatch, capsys, base=lambda _request: UNUSABLE)

    assert code == 1
    assert SAVES[name][1] in out
    assert (tmp_path / SAVES[name][0]).exists()


def test_a_judge_call_that_raises_with_an_empty_message_is_a_lost_call_and_exits_1(tmp_path, monkeypatch, capsys):
    def raises_without_a_message(_request: llm.Request) -> object:
        raise RuntimeError()

    code, out, err = run_leaf("eval score pointwise", "S0", tmp_path, monkeypatch, capsys, base=raises_without_a_message)

    assert code == 1
    assert "Saved evaluations to" in out
    assert "answer(s) failed" in err.strip().splitlines()[-1]


def test_a_pointwise_run_with_no_answer_to_judge_made_no_call_and_exits_0(tmp_path, monkeypatch, capsys):
    row = ROWS["eval score pointwise"]
    argv = row.argv(tmp_path, 1000.0)
    errored = [{"question_id": "Q1", "question_text": "q", "question": "q", "error": "timeout",
                "with_docs": {"answer": ""}, "without_docs": {"answer": ""}}]
    (tmp_path / "answers.json").write_text(json.dumps({"answers": errored}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    model = FaultModel(row.base, SCENARIO["S4"], row.target, row.make_reply, row.select, row.s2_from)
    with llm.use_adapter(model):
        cli.main()

    assert model.requests == [], "no call was made, so none was lost"
    assert "Saved evaluations to" in capsys.readouterr().out


def test_refine_without_fill_gaps_makes_no_call_and_exits_0(tmp_path, monkeypatch, capsys):
    row = ROWS["eval questions refine"]
    argv = [a for a in row.argv(tmp_path, 1000.0) if a != "--fill-gaps"]
    for flag in ("--fill-model", "--fill-provider"):
        i = argv.index(flag)
        del argv[i:i + 2]
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    model = FaultModel(row.base, SCENARIO["S4"], row.target, row.make_reply, row.select, row.s2_from)
    with llm.use_adapter(model):
        cli.main()

    assert model.requests == []
    assert "Refined questions saved to" in capsys.readouterr().out


@pytest.mark.parametrize("scenario", ["S3", "S7"])  # a permanent provider error; an error of a type nobody expects
@pytest.mark.parametrize("name", SIX)
def test_one_call_lost_while_the_run_went_on_saves_the_report_and_exits_1_not_5(name, scenario, tmp_path, monkeypatch,
                                                                              capsys):
    code, out, err = run_leaf(name, scenario, tmp_path, monkeypatch, capsys)
    saved, line = SIX[name]

    assert code == 1
    assert (tmp_path / saved).exists(), "the report is kept"
    assert line in out, "the saved line is printed before the exit"
    last = err.strip().splitlines()[-1]
    assert last.startswith(HOW_MANY[name]), f"the line says how many calls were lost: {last!r}"
    assert last.endswith(f"the result is in {tmp_path / saved}, so this exits 1")
    assert "Traceback" not in err


@pytest.mark.parametrize("name", SIX)
def test_a_transient_failure_the_retry_absorbs_loses_no_call_and_exits_0(name, tmp_path, monkeypatch, capsys):
    code, out, err = run_leaf(name, "S5", tmp_path, monkeypatch, capsys)

    assert code == 0
    assert SIX[name][1] in out
    assert "so this exits 1" not in err


@pytest.mark.parametrize("name", SIX)
def test_one_reply_that_does_not_parse_after_the_retries_is_a_lost_call_and_exits_1(name, tmp_path, monkeypatch,
                                                                                  capsys):
    code, out, err = run_leaf(name, "S0", tmp_path, monkeypatch, capsys, base=first_prompt_unusable(ROWS[name]))

    assert code == 1
    assert SIX[name][1] in out
    assert err.strip().splitlines()[-1].endswith(f"the result is in {tmp_path / SIX[name][0]}, so this exits 1")


def test_a_judge_that_lost_a_call_exits_1_before_the_strict_verdict_of_agreement(tmp_path, monkeypatch, capsys):
    row = ROWS["eval judge agreement"]
    monkeypatch.setattr("sys.argv", ["dokimi", *row.argv(tmp_path, 1000.0), "--strict"])
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    model = FaultModel(row.base, SCENARIO["S3"], row.target, row.make_reply, row.select, row.s2_from)
    with llm.use_adapter(model), pytest.raises(SystemExit) as stop:
        cli.main()

    assert stop.value.code == 1, "not 3 (an arm NOT MEASURED) and not 4 (JUDGE-DEPENDENT)"
    assert (tmp_path / "agreement.json").exists()
    assert "so this exits 1" in capsys.readouterr().err
