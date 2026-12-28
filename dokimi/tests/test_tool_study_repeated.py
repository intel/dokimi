# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

import pytest
from tool_study_cli import FIXTURE, invoke

from dokimi.files import InputError
from dokimi.tool_study.compare import load
from dokimi.tool_study.repeated import optimize_studies
from dokimi.tool_study.replay import check_callers, replay
from dokimi.tool_study.rules import diagnose


def arm(name, grades):
    result = load(str(FIXTURE))
    result["variant"] = name
    row = result["rows"][0]
    result["rows"] = [
        dict(row, task=str(i), passed=g, split="holdout" if i >= 3 else "train")
        for i, g in enumerate(grades)
    ]
    return result


def test_uncertain_loss_requires_confirmation(tmp_path, capsys):
    base = arm("base", [True, False, False, False])
    repeat = arm("repeat", [False, False, False, False])
    edit = arm("change", [False, True, True, True])
    edit["intervention"] = "error"
    edit["rows"][0]["exposed"] = True
    edit["rows"][1]["exposed"] = False
    for study in (base, repeat, edit):
        (tmp_path / study["variant"]).write_text(json.dumps(study))
    args = (
        "optimize",
        "--baseline",
        tmp_path / "base",
        "--repeat-baseline",
        tmp_path / "repeat",
        "--candidate",
        tmp_path / "change",
        "--check",
    )
    doc = invoke(capsys, *args, code=3)["data"]
    assert doc["selected"] == "change"
    tied = arm("tie", [False, True, False, True])
    assert optimize_studies(base, [tied], "tokens", repeat)["selected"] is None
    assert doc["unchanged_repeat"]["losses"] == [["0", "test", 1]]
    trial = doc["training"][0]
    assert trial["status"] == "repeat_required"
    assert trial["uncertain_losses"] == [["0", "test", 1]]
    assert trial["stable_gains"] == [["1", "test", 1], ["2", "test", 1]]
    assert doc["holdout"]["status"] == "no_observed_regression"
    assert doc["placements"][1] == {
        "variant": "change",
        "intervention": "error",
        "assigned": 3,
        "passed": 2,
        "exposed": 1,
        "unknown_exposure": 1,
    }
    repeat["rows"][-1]["passed"] = True
    edit["rows"][-1]["passed"] = False
    (tmp_path / "change").write_text(json.dumps(edit))
    (tmp_path / "repeat").write_text(json.dumps(repeat))
    assert invoke(capsys, *args, code=1)["data"]["status"] == "regression"


@pytest.mark.parametrize(("stock", "again", "changed", "control", "status"), [
    ([True, False, False], [True, False, False], [True, True, True], True, "regression"),
    ([None, False, False], [False, False, False], [False, True, True], False, "inconclusive"),
    ([False, False, False], [True, False, False], [True, False, True], False, "inconclusive"),
    ([False, False, True, True, True, False], [True, True, False, False, False, False],
     [True, True, True, True, False, True], False, "inconclusive"),
])
def test_repeat_training_guard(stock, again, changed, control, status):
    base, repeat, edit = (arm(name, grades) for name, grades in
                          [("base", stock), ("repeat", again), ("change", changed)])
    for study in (base, repeat, edit):
        for row in study["rows"][:-1]:
            row.update(split="train", calls=[])
        study["rows"][-1]["split"] = "holdout"
        study["rows"][0]["control"] = control
    if control:
        for study in (repeat, edit):
            study["rows"][0]["calls"] = [dict(kind="other", ok=True)]
    result = optimize_studies(base, [edit], "tokens", repeat)
    assert result["training"][0]["status"] == status
    assert result["selected"] is None


def test_clean_training_wins_over_a_larger_disputed_gain():
    base = arm("base", [True, False, False, False, False])
    repeat = arm("repeat", [False, False, False, False, False])
    disputed = arm("disputed", [False, True, True, True, True])
    clean = arm("clean", [True, True, False, False, True])
    for study in (base, repeat, disputed, clean):
        study["rows"][-2]["split"] = "train"
    result = optimize_studies(base, [disputed, clean], "tokens", repeat)
    assert [trial["status"] for trial in result["training"]] == ["repeat_required", "no_observed_regression"]
    assert result["selected"] == "clean"


def test_holdout_cannot_change_selection():
    base = arm("base", [True, False, False, False])
    repeat = arm("repeat", [True, False, False, False])
    bad = arm("error", [False, True, True, True])
    good = arm("help", [True, True, False, True])
    better = arm("name", [True, True, True, False])
    result = optimize_studies(base, [bad, good, better], "tokens", repeat)
    assert result["selected"] == "name"
    assert result["status"] == "inconclusive"
    assert result["training"][0]["stable_losses"] == [("0", "test", 1)]
    assert optimize_studies(base, [good], "tokens", repeat)["status"] == "no_observed_regression"
    assert optimize_studies(base, [bad], "tokens", repeat)["selected"] is None
    with pytest.raises(InputError, match="duplicate"):
        optimize_studies(base, [bad, bad], "tokens", repeat)
    repeat["rows"].pop(1)
    assert optimize_studies(base, [good], "tokens", repeat)["selected"] is None
    base["rows"].pop()
    with pytest.raises(InputError, match="holdout"):
        optimize_studies(base, [good], "tokens", repeat)


def test_stages_include_unknown_and_excluded():
    study = arm("baseline", [False] * 12)

    def target(ok, **extra):
        return [{"kind": "target", "ok": ok, **extra}]

    for r, calls in zip(
        study["rows"],
        [
            [],
            [dict(kind="other", ok=True), *target(False)],
            target(None),
            target(True),
            target(False, error="parse"),
            target(False, error="protocol"),
            [{"kind": "other", "ok": True}],
        ],
        strict=False,
    ):
        r["calls"] = calls
    for r, key in zip(
        study["rows"][7:], ["control", "invalid_reason", "passed", "passed", "policy"], strict=True
    ):
        r[key] = True
    study["rows"][8]["invalid_reason"] = "broken fixture"
    study["rows"][9]["passed"] = None
    study["rows"][11]["policy"] = "forbidden"
    assert diagnose(study)["stages"] == dict.fromkeys(
        [
            "discovery",
            "execution",
            "unknown",
            "verification",
            "arguments",
            "protocol",
            "selection",
            "control",
            "harness",
            "ungraded",
            "passed",
        ],
        1,
    ) | {"protocol": 2}


def test_public_names_and_caller_replay(tmp_path, capsys):
    old = {
        "interface": "cli",
        "schema_version": "tool_interface.v1",
        "operations": [{"id": "a", "name": "run", "aliases": ["go", "start"], "purpose": "apply"}],
    }
    new = {
        **old,
        "operations": [
            {"id": "a", "name": "apply", "aliases": ["run"], "purpose": "apply"},
            {"id": "b", "name": "start", "purpose": "different"},
        ],
    }
    before = arm("old", [True])
    after = arm("new", [False])
    for n, x in [("base", old), ("new", new), ("before", before), ("after", after)]:
        (tmp_path / n).write_text(json.dumps(x))
    args = (
        "replay-names",
        "--baseline",
        tmp_path / "base",
        "--candidate",
        tmp_path / "new",
        "--check",
    )
    result = invoke(capsys, *args, code=1)["data"]
    assert result["broken"] == 2
    assert [c["result"] for c in result["cases"]] == ["preserved", "missing", "redirected"]
    assert result["cases"][-1]["actual"] == "b"
    (tmp_path / "after").write_text(json.dumps(arm("new", [True])))
    doc = invoke(capsys, *args, "--callers", tmp_path / "before", tmp_path / "after", code=1)
    assert doc["data"]["callers"]["candidate"]["successes"] == 1
    assert doc["data"]["broken"] == 2
    (tmp_path / "after").write_text(json.dumps(after))
    (tmp_path / "new").write_text(json.dumps(old))
    doc = invoke(capsys, *args, "--callers", tmp_path / "before", tmp_path / "after", code=1)
    assert doc["data"]["callers"]["losses"] == [["0", "test", 1]]
    safe = replay(old, old)
    assert check_callers(safe, arm("x", [False]), after)["status"] == "inconclusive"
    assert check_callers(safe, before, arm("y", [True]))["status"] == "no_observed_regression"
    with pytest.raises(InputError, match="interfaces"):
        check_callers(safe, dict(before, interface="skill"), after)
    with pytest.raises(InputError, match="same interface"):
        replay(old, dict(old, interface="skill"))
