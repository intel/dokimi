# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`catalog novelty`: a model call that raised in a skill's analysis is recorded on its ok row, and the sweep exits 1 (#1852)."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi import cli, llm
from tests.exit_table_model import BY_ID, FaultModel
from tests.exit_table_rows import _novelty_base, _skill_file


def _sweep(tmp: Path, scenario: str, monkeypatch, *extra: str, message: list[str] | None = None) -> int:
    """The exit code of one `catalog novelty` run of one skill whose model follows ``scenario`` (S0, or S7: one call
    raises); the message of a stop with a text goes into ``message``."""
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    if not (tmp / "catalog").exists():
        _skill_file(tmp / "catalog")
    argv = ["catalog", "novelty", str(tmp / "catalog"), "--out-dir", str(tmp / "out"), "--model", "answerer-m",
            "--judge-model", "judge-m", "--concurrency", "1", "--max-usd", "1000", *extra]
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with llm.use_adapter(FaultModel(_novelty_base, BY_ID[scenario], 2)):
        try:
            cli.main()
        except SystemExit as stop:
            if message is not None and not isinstance(stop.code, int):
                message.append(str(stop.code))
            return stop.code if isinstance(stop.code, int) else 1
    return 0


def _rows(tmp: Path) -> list[dict]:
    lines = (tmp / "out" / "sweep.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_a_call_that_raised_leaves_an_ok_row_with_its_numbers_and_the_sweep_exits_1(tmp_path, monkeypatch, capsys):
    # docs/quickstart.md exit codes: `catalog novelty` exits 1 once it has written its rows when a model call failed
    said: list[str] = []
    assert _sweep(tmp_path, "S7", monkeypatch, message=said) == 1
    assert said and "1 of 1 had a model call fail in their analysis" in said[0] and "were not measured" not in said[0]
    (row,) = _rows(tmp_path)
    assert row["status"] == "ok" and row["new_lenient"] is not None
    assert "the provider returned something unforeseen" in row["failed_calls"]
    printed = capsys.readouterr()
    assert "# novelty sweep: 1 measured (1 with a failed model call), 0 partial, 0 error" in printed.out
    assert ": ok new " in printed.err and "(a model call failed)" in printed.err


def test_a_sweep_with_no_failed_call_has_no_field_and_exits_0(tmp_path, monkeypatch, capsys):
    assert _sweep(tmp_path, "S0", monkeypatch) == 0
    (row,) = _rows(tmp_path)
    assert row["status"] == "ok" and "failed_calls" not in row
    assert "failed model call" not in capsys.readouterr().out


def test_resume_measures_again_a_skill_whose_row_has_a_failed_call(tmp_path, monkeypatch):
    assert _sweep(tmp_path, "S7", monkeypatch) == 1
    assert _sweep(tmp_path, "S0", monkeypatch, "--resume") == 0
    (row,) = _rows(tmp_path)
    assert row["status"] == "ok" and "failed_calls" not in row


def test_summary_only_counts_the_failed_calls_of_a_written_sweep(tmp_path, monkeypatch, capsys):
    assert _sweep(tmp_path, "S7", monkeypatch) == 1
    capsys.readouterr()
    assert _sweep(tmp_path, "S0", monkeypatch, "--summary-only") == 0
    assert "# novelty sweep: 1 measured (1 with a failed model call)" in capsys.readouterr().out
