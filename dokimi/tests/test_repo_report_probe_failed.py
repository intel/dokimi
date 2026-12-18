# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo report` on cells a failed host probe left unrun: probe failed, neither missing nor unsupported (#687).

No docker, no LLM: the probe container is answered by :class:`HostRunner`, the agent by the fake harness.
"""

from __future__ import annotations

import pytest

from dokimi.repos.compare import load_batches
from dokimi.repos.report import format_report, summarize
from repo_host_fakes import AMD_CPUINFO, HostRunner, probe_out, race_repo, run_repo

RACE_CELLS = ["fix_race__guidance-raw__m-1__r1", "fix_race__guidance-raw__m-1__r2"]


def test_a_failed_probe_leaves_its_cells_probe_failed_not_missing(tmp_path, monkeypatch, capsys):
    root, out = race_repo(tmp_path), tmp_path / "runs"
    with pytest.raises(SystemExit):  # the run still fails: its cells were not run
        run_repo(root, out, HostRunner(None), monkeypatch, "--task", "fix_add", "--task", "fix_race")
    capsys.readouterr()
    summary = summarize(out / "b1")
    assert summary["missing"] == [] and summary["unsupported"] == []
    assert [u["cell"] for u in summary["probe_failed"]] == RACE_CELLS
    assert all("cannot tell on this host" in u["reason"] for u in summary["probe_failed"])
    assert load_batches([out / "b1"])[1] == []  # `repo compare` counts them missing no more than the report does
    text = format_report(summary)
    assert "2 finished cells, 0 missing" in text
    assert "probe failed (not run; rerun on a host whose probe works): fix_race, 2 cell(s): needs" in text


def test_a_capable_run_that_stops_early_turns_the_unreached_probe_failed_cell_missing(tmp_path, monkeypatch, capsys):
    root, out = race_repo(tmp_path), tmp_path / "runs"
    with pytest.raises(SystemExit):
        run_repo(root, out, HostRunner(None), monkeypatch, "--task", "fix_race")
    with pytest.raises(SystemExit):  # the probe works now; the budget stops the run after one cell
        run_repo(root, out, HostRunner(probe_out(affinity=8)), monkeypatch, "--task", "fix_race", "--max-usd", "0.005")
    capsys.readouterr()
    summary = summarize(out / "b1")
    assert summary["probe_failed"] == [] and summary["missing"] == [RACE_CELLS[1]]


def test_a_cell_the_failed_probe_left_keeps_what_an_earlier_run_wrote(tmp_path, monkeypatch, capsys):
    root, out = race_repo(tmp_path), tmp_path / "runs"
    with pytest.raises(SystemExit):
        run_repo(root, out, HostRunner(probe_out(affinity=8)), monkeypatch, "--task", "fix_race", "--max-usd", "0.005")
    (out / "b1" / RACE_CELLS[0] / "result.json").unlink()  # started, never finished
    with pytest.raises(SystemExit):
        run_repo(root, out, HostRunner(None), monkeypatch, "--task", "fix_race")
    capsys.readouterr()
    assert (out / "b1" / RACE_CELLS[0] / "meta.json").is_file()  # a failed probe is no verdict: nothing is removed
    assert [u["cell"] for u in summarize(out / "b1")["probe_failed"]] == RACE_CELLS


def test_a_failed_probe_after_an_unsupported_verdict_leaves_the_cells_one_state(tmp_path, monkeypatch, capsys):
    root, out = race_repo(tmp_path), tmp_path / "runs"
    with pytest.raises(SystemExit):  # the probe works and the host misses the task
        run_repo(root, out, HostRunner(probe_out(cpuinfo=AMD_CPUINFO)), monkeypatch, "--task", "fix_race")
    assert [u["cell"] for u in summarize(out / "b1")["unsupported"]] == RACE_CELLS
    with pytest.raises(SystemExit):
        run_repo(root, out, HostRunner(None), monkeypatch, "--task", "fix_race")
    capsys.readouterr()
    summary = summarize(out / "b1")
    assert summary["unsupported"] == [] and [u["cell"] for u in summary["probe_failed"]] == RACE_CELLS
    assert "unsupported (not run" not in format_report(summary)
