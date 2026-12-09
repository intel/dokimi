# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A cost the agent's trace reports that is not a finite number of 0 or more is unknown, so ``--max-usd`` still stops (#1778).

No docker, no LLM: the fake runner and the fake agent of ``repo_eval_fixture``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

import repo_eval_fixture as fx
from dokimi.repos.events import convert

_COUNTED_COST = (
    'calls = Path(os.environ["FAKE_MARKER"])\n'
    'n = int(calls.read_text()) if calls.exists() else 0\n'
    'calls.write_text(str(n + 1))\n'
    'result["total_cost_usd"] = float("%s") if n == 0 else 1.5\n'
    'lines.append(result)\n')


def _result(cost) -> str:
    record = {"type": "result", "subtype": "success", "result": "done", "num_turns": 1}
    return json.dumps({**record, **({} if cost is ... else {"total_cost_usd": cost})})


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), float("-inf"), 1e999, -10, -0.01, True, False, "0.5", [1], {}])
def test_a_cost_that_is_not_a_finite_number_of_0_or_more_is_unknown(cost):
    out = convert("claude-stream-json", _result(cost))

    assert out.cost_usd is None
    assert any(e.startswith("result total_cost_usd ") and e.endswith("is not a finite number of 0 or more; recorded as null")
               for e in out.errors)


def test_an_overflow_literal_in_the_trace_text_is_unknown():
    out = convert("claude-stream-json", '{"type": "result", "result": "done", "total_cost_usd": 1e999}')

    assert (out.cost_usd, len(out.errors)) == (None, 1)


def test_the_error_line_names_the_value():
    assert convert("claude-stream-json", _result("0.5")).errors == [
        "result total_cost_usd '0.5' is not a finite number of 0 or more; recorded as null"]


@pytest.mark.parametrize("cost", [None, ...])
def test_a_null_or_missing_cost_is_unknown_with_no_error_line(cost):
    out = convert("claude-stream-json", _result(cost))

    assert (out.cost_usd, out.errors) == (None, [])


@pytest.mark.parametrize("cost", [0, 0.0, 0.01, 2])
def test_a_finite_cost_of_0_or_more_is_kept_as_reported(cost):
    out = convert("claude-stream-json", _result(cost))

    assert (out.cost_usd, type(out.cost_usd), out.errors) == (cost, type(cost), [])


@pytest.fixture
def batch(tmp_path, monkeypatch):
    root, _ = fx.make_repo(tmp_path)
    harness = fx.FAKE_HARNESS.replace("lines.append(result)\n", _COUNTED_COST % "nan")
    assert harness != fx.FAKE_HARNESS
    with mock.patch.object(fx, "FAKE_HARNESS", harness):
        exe, profile = fx.fake_harness(tmp_path)
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: fx.FakeRunner())
    monkeypatch.setenv("FAKE_ACTION", "fix")
    monkeypatch.setenv("FAKE_MARKER", str(tmp_path / "calls"))
    out = tmp_path / "runs"
    argv = ["repo", "run", f"{root}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness", str(profile),
            "--bin", str(exe), "--model", "m-1", "--name", "b1", "--out", str(out), "--cache-root", str(out / "caches"),
            "--agent-network", "host", "--arm", "guidance:none", "--task", "fix_add", "--reps", "4", "--max-usd", "3"]
    return argv, out / "b1"


def _invoke(argv) -> int:
    args = fx.cli_parser().parse_args(argv)
    try:
        args.func(args)
    except SystemExit as exc:
        return exc.code
    return 0


def test_a_nan_cost_in_the_first_cell_is_charged_its_cap_and_the_batch_cap_still_stops(batch, capsys):
    argv, out = batch

    code = _invoke(argv)

    cells = sorted(out.glob("*/result.json"))
    first = json.loads(cells[0].read_text())["agent"]
    spent = json.loads((out / "_eval/spend.json").read_text())["spent_usd"]
    stdout = capsys.readouterr().out
    assert (code, len(cells)) == (3, 2)
    assert (first["cost_usd"], first["charged_usd"]) == (None, 2.0)
    assert any("total_cost_usd 'nan' is not a finite number of 0 or more" in e for e in first["trace_errors"])
    assert spent == pytest.approx(2.0 + 1.5)
    assert "2 ran" in stdout and "2 not started (batch budget)" in stdout and "nan" not in stdout


def test_a_second_invocation_is_not_refused_for_an_unusable_spend_file(batch, capsys):
    argv, out = batch
    _invoke(argv)
    capsys.readouterr()

    code = _invoke(argv)

    captured = capsys.readouterr()
    assert code == 3 and "not a usable total" not in captured.out + captured.err
    assert len(list(out.glob("*/result.json"))) == 2
    assert Path(out / "_eval/spend.json").read_text().count("NaN") == 0
