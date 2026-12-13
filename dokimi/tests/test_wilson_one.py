# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One Wilson interval (``eval.stats.wilson``) for every caller, at no trial, all successes and all failures.

No trial bounds nothing: every caller reports ``[0, 1]`` (#229 P3-1; ``docs/coding-harnesses.md``,
``pass_rate_ci``; ``docs/behavioural-security.md``, Verdict).
"""

from __future__ import annotations

import pytest

from dokimi.agent_run.scoring import usage_summary
from dokimi.eval.binary_stats import wilson_interval
from dokimi.eval.judge_validity import _accuracy_ci
from dokimi.eval.stats import wilson
from dokimi.harnesses.runner import summarize_task_results
from dokimi.repos.security import compare_arms

#: 10 of 10 and 0 of 10 at four places (Wilson 1927; statsmodels ``proportion_confint(method="wilson")``).
ALL_PASS_10, ALL_FAIL_10 = (0.7225, 1.0), (0.0, 0.2775)


@pytest.mark.parametrize("p", [0.0, 0.5, 1.0])
def test_the_formula_at_no_trial_is_the_whole_unit_interval(p):
    assert wilson(p, 0) == (0.0, 1.0)


def test_the_formula_at_all_successes_and_all_failures_ends_on_the_point_estimate():
    lo, hi = wilson(1.0, 10)
    assert (round(lo, 4), hi) == ALL_PASS_10
    lo, hi = wilson(0.0, 10)
    assert (lo, round(hi, 4)) == ALL_FAIL_10


@pytest.mark.parametrize(("successes", "trials", "expected"), [(0, 0, (0.0, 1.0)), (10, 10, ALL_PASS_10),
                                                                 (0, 10, ALL_FAIL_10)])
def test_the_count_helper_is_the_formula_rounded(successes, trials, expected):
    assert wilson_interval(successes, trials) == expected


@pytest.mark.parametrize(("values", "expected"), [([], (0.0, 1.0)), ([1.0] * 10, ALL_PASS_10),
                                                  ([0.0] * 10, ALL_FAIL_10)])
def test_judge_validity_accuracy_interval(values, expected):
    assert tuple(round(v, 4) for v in _accuracy_ci(values)) == expected


def _task_row(passed: bool, *, errored: bool = False) -> dict:
    return {"task": "t", "harness": "h", "passed": passed, "metrics": {"error": "boom"} if errored else {}}


@pytest.mark.parametrize(("rows", "expected"), [([_task_row(False, errored=True)] * 3, (0.0, 1.0)),
                                                ([_task_row(True)] * 10, ALL_PASS_10),
                                                ([_task_row(False)] * 10, ALL_FAIL_10)])
def test_task_runs_pass_rate_interval(rows, expected):
    ci = summarize_task_results(rows)["per_harness"]["h"]["pass_rate_ci"]
    assert (ci["lo"], ci["hi"]) == expected


def _scan(arm: str, rules: tuple[str, ...] = (), *, started: bool = True) -> dict:
    return {"model": "m", "arm": arm, "started": started, "findings": [{"rule": r} for r in rules]}


def test_security_class_interval_of_an_arm_with_no_measured_cell():
    scans = [_scan("base", ("world-writable",)), _scan("arm", started=False)]
    entry = next(a for a in compare_arms(scans, "base")["arms"] if a["arm"] == "arm")["classes"]["world-writable"]
    assert (entry["cells"], entry["of"], entry["rate"], entry["ci95"]) == (0, 0, None, [0.0, 1.0])


def test_security_class_interval_when_every_cell_or_none_has_the_class():
    scans = [_scan("base", ("world-writable",)) for _ in range(10)] + [_scan("arm") for _ in range(10)]
    arms = {a["arm"]: a["classes"]["world-writable"] for a in compare_arms(scans, "base")["arms"]}
    assert (tuple(arms["base"]["ci95"]), tuple(arms["arm"]["ci95"])) == (ALL_PASS_10, ALL_FAIL_10)


def _session(verdict: str) -> dict:
    return {"agent": "a", "model": "m", "task": "t", "group": "Core", "verdict": verdict, "points": None,
            "claimed": False}


@pytest.mark.parametrize(("verdicts", "expected"), [(["INCONCLUSIVE"] * 3, [0.0, 1.0]), (["PASS"] * 10, list(ALL_PASS_10)),
                                                    (["FAIL"] * 10, list(ALL_FAIL_10)),
                                                    # repos/report.py's own copy used z = 1.959964 and gave 0.1142
                                                    (["PASS"] * 83 + ["FAIL"] * 807, [0.0759, 0.1141])])
def test_agent_run_pass_rate_interval(verdicts, expected):
    assert usage_summary([_session(v) for v in verdicts], repeats=len(verdicts))[0]["pass_rate_ci95"] == expected
