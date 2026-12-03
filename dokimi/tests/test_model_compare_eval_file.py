# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``report model-compare`` refuses the eval file ``evaluate`` writes: it is not a judged arms file (#1586)."""

from __future__ import annotations

import json

import pytest

from dokimi import cli
from dokimi.report.model_compare import load_run
from dokimi.utils import InputError

_EVAL_FILE = {"evaluations": [
    {"question_id": f"q{i}", "question_text": "Q?", "difficulty": "easy",
     "with_docs": {"aggregate": 80}, "without_docs": {"aggregate": 60}, "delta": 20}
    for i in (1, 2, 3)]}


def test_load_run_refuses_an_eval_file_naming_the_file_and_baseline_arm(tmp_path):
    p = tmp_path / "eval.json"
    p.write_text(json.dumps(_EVAL_FILE), encoding="utf-8")
    with pytest.raises(InputError, match=r"eval\.json is not a judged arms file: it has no baseline_arm"):
        load_run(str(p))


def test_report_model_compare_refuses_an_eval_file_with_exit_2_and_no_report(tmp_path, monkeypatch, capsys):
    p = tmp_path / "eval.json"
    p.write_text(json.dumps(_EVAL_FILE), encoding="utf-8")
    out = tmp_path / "mc.md"
    monkeypatch.setattr("sys.argv", ["dokimi", "report", "model-compare", "--regular-runs", str(p),
                                     "--run-ids", "a", "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert f"{p} is not a judged arms file: it has no baseline_arm" in capsys.readouterr().err
    assert not out.exists()
