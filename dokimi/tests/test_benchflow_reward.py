# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A BenchFlow reward that is not a finite number in [0, 1] is no reward: an error cell, not a pass (#1778).

Mirrors the Harbor reader of a verifier's reward (``harnesses/verifier_reward.py``). No docker, no ``bench``.
"""

from __future__ import annotations

import pytest

from dokimi.artifacts import validate_artifact
from dokimi.harnesses import TaskSuiteRunner, load_task
from dokimi.harnesses.benchflow import parse_result
from dokimi.harnesses.registry import create_harness
from test_benchflow_harness import _RESULT, _fake_bench, _hermetic, _task  # noqa: F401  # _hermetic: the autouse fixture

_NOT_FINITE = "benchflow: rewards.reward is not a finite number: "
_OUT_OF_RANGE = "benchflow: rewards.reward is not between 0 and 1: "

_BAD = [
    pytest.param(float("inf"), _NOT_FINITE + "inf", id="inf"),
    pytest.param(float("-inf"), _NOT_FINITE + "-inf", id="-inf"),
    pytest.param(float("nan"), _NOT_FINITE + "nan", id="nan"),
    pytest.param(10 ** 400, _NOT_FINITE + repr(10 ** 400)[:50], id="int-past-float"),
    pytest.param(7.5, _OUT_OF_RANGE + "7.5", id="7.5"),
    pytest.param(2, _OUT_OF_RANGE + "2", id="2"),
    pytest.param(-1, _OUT_OF_RANGE + "-1", id="-1"),
    pytest.param(-0.01, _OUT_OF_RANGE + "-0.01", id="-0.01"),
]


@pytest.mark.parametrize(("raw", "error"), _BAD)
def test_parse_result_a_reward_that_is_not_a_finite_number_in_0_1_is_no_reward(raw, error):
    reward, m = parse_result({**_RESULT, "rewards": {"reward": raw}})

    assert reward is None and m["error"] == error


@pytest.mark.parametrize("raw", [True, "1.0", None, [1.0]])
def test_parse_result_a_reward_that_is_no_number_is_no_reward_with_no_message_of_its_own(raw):
    reward, m = parse_result({**_RESULT, "rewards": {"reward": raw}})

    assert reward is None and "error" not in m


@pytest.mark.parametrize(("raw", "kept"), [(0, 0.0), (0.0, 0.0), (1, 1.0), (1.0, 1.0), (0.667, 0.667)])
def test_parse_result_keeps_a_reward_in_0_1(raw, kept):
    reward, m = parse_result({**_RESULT, "rewards": {"reward": raw}})

    assert (reward, type(reward), "error" in m) == (kept, float, False)


def test_parse_result_an_invalid_reward_keeps_the_error_benchflow_reports_beside_it():
    reward, m = parse_result({**_RESULT, "rewards": {"reward": float("nan")}, "error": "ACP error",
                              "error_category": "acp_error"})

    assert reward is None and m["error"] == _NOT_FINITE + "nan"
    assert m["benchflow_error"] == "ACP error"


def test_parse_result_an_out_of_range_reward_message_cuts_a_long_number():
    """#1778: the message of an out-of-range reward is bounded, as the non-finite one is."""
    raw = 10 ** 300
    reward, m = parse_result({**_RESULT, "rewards": {"reward": raw}})

    assert reward is None and m["error"] == _OUT_OF_RANGE + repr(raw)[:50]


@pytest.mark.parametrize("rewards", [{}, {"reward": "1.0"}, {"reward": True}])
def test_parse_result_a_complete_scoring_with_no_usable_reward_is_not_called_incomplete(rewards):
    """#1778: only a scoring that did not complete is 'scoring incomplete'."""
    reward, m = parse_result({**_RESULT, "rewards": rewards, "scoring": {"status": "complete"}})

    assert reward is None and "error" not in m


@pytest.mark.parametrize("scoring", [{"status": "pending"}, {}, "complete"])
def test_parse_result_a_scoring_that_is_not_complete_with_no_reward_is_called_incomplete(scoring):
    reward, m = parse_result({**_RESULT, "rewards": {}, "scoring": scoring})

    assert reward is None and m["error"] == "benchflow: scoring incomplete"


def test_parse_result_an_incomplete_scoring_still_says_so_over_an_invalid_reward():
    reward, m = parse_result({**_RESULT, "rewards": {"reward": 7.5}, "scoring": {"status": "pending"}})

    assert reward is None and m["error"] == "benchflow: scoring incomplete"


@pytest.mark.parametrize(("raw", "error"), [p for p in _BAD if p.id not in ("int-past-float", "2", "-0.01")])
def test_run_a_reward_that_is_not_a_finite_number_in_0_1_is_an_error_cell(tmp_path, monkeypatch, raw, error):
    task = load_task(_task(tmp_path))
    bench = _fake_bench(monkeypatch, {**_RESULT, "rewards": {"reward": raw}})

    res = create_harness("benchflow:claude-agent-acp", runner=bench).run(task, model="m", output_dir=tmp_path / "o")

    assert (res.passed, res.reward, res.metrics["error"]) == (False, None, error)


def test_suite_counts_an_infinite_reward_as_an_errored_cell_not_a_pass(tmp_path, monkeypatch):
    task = load_task(_task(tmp_path))
    bench = _fake_bench(monkeypatch, {**_RESULT, "rewards": {"reward": float("inf")}})

    report = TaskSuiteRunner(tasks=[task], harnesses=["benchflow:claude-agent-acp"],
                             baseline_harness="benchflow:claude-agent-acp", output_root=tmp_path / "runs",
                             runner=bench).run()

    validate_artifact("task_runs", report)
    stats = report["summary"]["per_harness"]["benchflow:claude-agent-acp"]
    assert (stats["n"], stats["errored"], stats["scored"], stats["passed"], stats["pass_rate"]) == (1, 1, 0, 0, None)


@pytest.mark.parametrize("rewards", [{}, {"reward": "1"}, {"reward": True}])
def test_run_a_complete_scoring_with_no_usable_reward_is_an_error_cell_not_incomplete(tmp_path, monkeypatch, rewards):
    """#1778: the cell says 'no rewards.reward', not 'scoring incomplete', and stays out of pass_rate."""
    task = load_task(_task(tmp_path))
    bench = _fake_bench(monkeypatch, {**_RESULT, "rewards": rewards, "scoring": {"status": "complete"}})

    res = create_harness("benchflow:claude-agent-acp", runner=bench).run(task, output_dir=tmp_path / "o")
    report = TaskSuiteRunner(tasks=[task], harnesses=["benchflow:claude-agent-acp"],
                             output_root=tmp_path / "runs", runner=bench).run()

    assert (res.reward, res.passed) == (None, False)
    assert res.metrics["error"] == "BenchFlow result.json has no rewards.reward (exit 0)"
    stats = report["summary"]["per_harness"]["benchflow:claude-agent-acp"]
    assert (stats["errored"], stats["passed"], stats["pass_rate"]) == (1, 0, None)
