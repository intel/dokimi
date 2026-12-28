# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Coding harnesses guide, 'Solver endings and task verdicts'."""

from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest

from dokimi.report.completion import CompletionReplay, Verdicts, completion_counts, replay_completion
from dokimi.report.task_runs_report import render_task_runs_report


def _row(reason, passed=True, harness="docker-claude", **metrics):
    return {"harness": harness, "task": "one", "passed": passed,
            "metrics": {"terminal_reason": reason, **metrics}}


def test_replay_partitions_only_passes_per_harness_and_leaves_rows_intact():
    rows = [_row("success"), _row("no_result"), _row(None), _row("success", False),
            _row("no_result", False), _row(None, False),
            _row("completed", harness="other"), _row("completed", harness="other")]
    saved = deepcopy(rows)
    groups = completion_counts(iter(rows))
    assert groups == {
        "docker-claude": {"success": Verdicts(1, 1, 0), "no_result": Verdicts(1, 1, 0), None: Verdicts(1, 1, 0)},
        "other": {"completed": Verdicts(2, 0, 0)},
    }
    accepted = {"completed", "success"}
    assert replay_completion(groups["docker-claude"], accepted=accepted) == CompletionReplay(1, 1, 1)
    snapshot = replay_completion(groups["docker-claude"], accepted=accepted)
    with pytest.raises(FrozenInstanceError):
        snapshot.lost = 0
    assert replay_completion(groups["other"], accepted=accepted) == CompletionReplay(2, 0, 0)
    assert replay_completion(groups["other"], accepted=set()) == CompletionReplay(0, 2, 0)
    assert rows == saved


@pytest.mark.parametrize("reason", [None, "", " \t", 1, True, [], {}])
def test_missing_ending_is_unknown_even_for_empty_gate(reason):
    counts = completion_counts([_row(reason)])["docker-claude"]
    assert counts == {None: Verdicts(1, 0, 0)}
    assert replay_completion(counts, accepted=set()) == CompletionReplay(0, 0, 1)


def test_omit_dry_runs_and_keep_errors_out_of_verdicts():
    rows = [_row("completed", dry_run=True), _row("success", error="failed"),
            _row("success", False, solver_error="missing plugin"), _row("success", 1),
            _row("success", "false"), _row("success", None)]
    assert completion_counts(rows) == {"docker-claude": {"success": Verdicts(0, 0, 5)}}
    assert completion_counts([]) == {}


def test_report_preserves_missing_reasons_and_escapes_endings_without_reading_solver_files():
    data = {"results": [_row(None, harness="no-data"), _row(None), _row("done", harness="other", dry_run=True)]}
    assert "Solver endings" not in render_task_runs_report(data)
    data["results"].extend([_row("success", False, solver_timeout="60s"), _row("a|b\nx", harness="x|y"),
                            _row("success", solver_error="unavailable")])
    md = render_task_runs_report(data)
    section = md.split("## Solver endings and task verdicts")[1].split("## ")[0]
    assert "| `docker-claude` | Unreported | 1 | 0 | 0 |" in section
    assert "| `docker-claude` | `solver_timeout` | 0 | 1 | 0 |" in section
    assert "| `docker-claude` | `success` | 0 | 0 | 1 |" in section
    assert r"| `x\|y` | `a\|b x` | 1 | 0 | 0 |" in section
    assert "other" not in section
    assert "no-data" not in section
