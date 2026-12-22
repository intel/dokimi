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
