# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval skill-coverage`` and its stops: its caps (#2234) and a transient error that outlasts the retries (#2296).

docs/quickstart.md, "Exit codes": the run stops at the cap after its first call (exit 1, no map written), while a
cap its estimate does not fit, or a ``--max-calls`` below its two calls, refuses it before any call (exit 3). A
transient error that ran out of retries is exit 1 with no map written, at either call.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import caching, cli, llm
from tests.exit_table_model import BY_ID, FaultModel
from tests.exit_table_rows_judges import JUDGES

ROW = {c.name: c for c in JUDGES}["eval skill-coverage"]


def run_coverage(tmp: Path, monkeypatch, capsys, *cap: str, scenario: str = "S0",
                 target: int = ROW.target) -> tuple[int, str, FaultModel]:
    """The exit code and stderr of the command under the flags ``cap`` (one call is priced 1.0), and the model."""
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    argv = ROW.argv(tmp, 1000.0)
    del argv[argv.index("--max-usd"):argv.index("--max-usd") + 2]
    monkeypatch.setattr("sys.argv", ["dokimi", *argv, *cap])
    model = FaultModel(ROW.base, BY_ID[scenario], target, ROW.make_reply, ROW.select, ROW.s2_from)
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


def test_a_transient_error_on_the_mapping_call_that_outlasts_the_retries_exits_1_with_no_map(tmp_path, monkeypatch,
                                                                                            capsys):
    code, err, _model = run_coverage(tmp_path, monkeypatch, capsys, scenario="S6", target=2)

    assert code == 1
    assert err.strip().splitlines()[-1] == ("Error: a transient error ran out of retries: 429 rate limit; "
                                            "nothing was written")
    assert not (tmp_path / "coverage.json").exists()


def test_the_json_document_of_a_transient_stop_is_failed_and_holds_the_cost_of_the_first_call(tmp_path, monkeypatch,
                                                                                              capsys):
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    monkeypatch.setattr("sys.argv", ["dokimi", *ROW.argv(tmp_path, 1000.0), "--json"])
    with llm.use_adapter(FaultModel(ROW.base, BY_ID["S6"], 2)), pytest.raises(SystemExit) as stop:
        cli.main()

    document = json.loads(capsys.readouterr().out)
    assert stop.value.code == 1
    assert (document["status"], document["limits"]) == ("failed", [])
    assert document["reason"].startswith("a transient error ran out of retries: 429 rate limit")
    assert (document["cost"]["calls"], document["cost"]["spent_usd"]) == (1, 1.0)


@pytest.mark.parametrize("cap", [("--max-calls", "2"), ("--max-usd", "2")])
def test_a_cap_that_fits_both_calls_does_not_stop_the_run(cap, tmp_path, monkeypatch, capsys):
    code, _err, model = run_coverage(tmp_path, monkeypatch, capsys, *cap)

    assert code == 0
    assert len(model.requests) == 2
    assert (tmp_path / "coverage.json").exists()
