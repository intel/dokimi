# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval skill-coverage`` and its caps: exit 1 when ``--max-usd`` stops it mid-run, exit 3 before the first call (#2234).

docs/quickstart.md, "Exit codes": the run stops at the cap after its first call (exit 1, no map written), while a
cap its estimate does not fit, or a ``--max-calls`` below its two calls, refuses it before any call (exit 3).
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import caching, cli, llm
from tests.exit_table_model import BY_ID, FaultModel
from tests.exit_table_rows_judges import JUDGES

ROW = {c.name: c for c in JUDGES}["eval skill-coverage"]


def run_coverage(tmp: Path, monkeypatch, capsys, *cap: str) -> tuple[int, str, FaultModel]:
    """The exit code and stderr of the command under the cap flags ``cap`` (one call is priced 1.0), and the model."""
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    argv = ROW.argv(tmp, 1000.0)
    del argv[argv.index("--max-usd"):argv.index("--max-usd") + 2]
    monkeypatch.setattr("sys.argv", ["dokimi", *argv, *cap])
    model = FaultModel(ROW.base, BY_ID["S0"], ROW.target, ROW.make_reply, ROW.select, ROW.s2_from)
    code = 0
    with llm.use_adapter(model):
        try:
            cli.main()
        except SystemExit as stop:
            code = 0 if stop.code is None else stop.code
    return code, capsys.readouterr().err, model


def test_max_usd_reached_after_the_first_call_exits_1_with_the_reason_and_no_map(tmp_path, monkeypatch, capsys):
    code, err, model = run_coverage(tmp_path, monkeypatch, capsys, "--max-usd", "1")

    assert code == 1
    assert len(model.requests) == 1, "the cap stopped the second call"
    assert err.strip().splitlines()[-1].startswith("Error: the --max-usd cap was reached: spend cap reached: $1.00 of $1.00")
    assert not (tmp_path / "coverage.json").exists(), "no map is written"


def test_a_max_usd_over_the_estimate_refuses_the_run_before_the_first_call_with_exit_3(tmp_path, monkeypatch, capsys):
    code, err, model = run_coverage(tmp_path, monkeypatch, capsys, "--max-usd", "0.0001")

    assert code == 3
    assert model.requests == []
    assert "no call was made" in err


def test_a_max_calls_below_the_two_calls_refuses_the_run_before_the_first_call_with_exit_3(tmp_path, monkeypatch, capsys):
    code, err, model = run_coverage(tmp_path, monkeypatch, capsys, "--max-calls", "1")

    assert code == 3
    assert model.requests == []
    assert "is below the 2 model calls this command makes" in err


@pytest.mark.parametrize("cap", [("--max-calls", "2"), ("--max-usd", "2")])
def test_a_cap_that_fits_both_calls_does_not_stop_the_run(cap, tmp_path, monkeypatch, capsys):
    code, _err, model = run_coverage(tmp_path, monkeypatch, capsys, *cap)

    assert code == 0
    assert len(model.requests) == 2
    assert (tmp_path / "coverage.json").exists()
