# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exit codes and evidence for checked tool-study optimization."""

import json
from copy import deepcopy

import pytest
from tool_study_cli import FIXTURE, invoke

from dokimi.tool_study.compare import load


def test_checked_optimization_requires_holdout_improvement(tmp_path, capsys):
    base = load(str(FIXTURE))
    base["interface"] = "skill"
    for row in base["rows"]:
        row.update(passed=True, turns=4)
    candidate = {**deepcopy(base), "variant": "name + note"}
    a, b = tmp_path / "base", tmp_path / "candidate"
    a.write_text(json.dumps(base))
    args = ("optimize", "--baseline", a, "--candidate", b, "--tie-breaker", "turns", "--check")

    def check(code):
        b.write_text(json.dumps(candidate))
        return invoke(capsys, *args, code=code)

    assert check(3)["data"]["selected"] is None
    candidate["rows"][0]["turns"] = 2
    assert check(3)["verdict"] == "inconclusive"
    candidate["rows"][1]["turns"] = 2
    assert check(0)["verdict"] == "pass"
    candidate["rows"][1]["passed"] = False
    assert check(1)["verdict"] == "fail"
    candidate["rows"].pop()
    assert check(3)["data"]["holdout"]["unpaired"]


@pytest.mark.parametrize("incomplete", ["unpaired", "ungraded"])
@pytest.mark.parametrize(("before", "after", "reason"), [
    ({"passed": True}, {"passed": False}, "losses"),
    ({"control": True, "calls": []}, {"calls": [dict(kind="other", ok=True)]}, "new_overcalls"),
    ({"passed": False, "policy": "forbidden", "calls": [dict(kind="target", role="requested", ok=True)]},
     {"calls": []}, "violations"),
])
def test_checked_optimization_reports_regression_with_incomplete_holdout(tmp_path, capsys,
                                                                        before, after, reason, incomplete):
    base = load(str(FIXTURE))
    base["rows"].append(dict(base["rows"][1], task="incomplete-pair"))
    base["rows"][1].update(before)
    candidate = {**deepcopy(base), "variant": "candidate"}
    candidate["rows"][0]["passed"] = True
    candidate["rows"][1].update(after)
    if incomplete == "unpaired":
        candidate["rows"].pop()
    else:
        candidate["rows"][-1]["passed"] = None
    a, b = tmp_path / "base", tmp_path / "candidate"
    a.write_text(json.dumps(base))
    b.write_text(json.dumps(candidate))
    report = invoke(capsys, "optimize", "--baseline", a, "--candidate", b, "--check", code=1)
    assert report["verdict"] == "fail"
    holdout = report["data"]["holdout"]
    assert holdout[reason] and holdout[incomplete]
    assert holdout["status"] == "inconclusive"
