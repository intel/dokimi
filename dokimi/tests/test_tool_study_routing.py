# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the independent grades and case matching in docs/tool-study.md, Routing decisions."""

import json

import pytest

from dokimi.files import InputError
from dokimi.tool_study.routing import report
from tool_study_cli import FIXTURE, invoke

SAMPLE = FIXTURE.with_name("routing_study.v1.json")


@pytest.fixture
def study():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _write(tmp_path, study):
    path = tmp_path / "study.json"
    path.write_text(json.dumps(study), encoding="utf-8")
    return str(path)


def test_declined_handoff_and_free_text_abstention(capsys):
    data = invoke(capsys, "routing", "--suite", SAMPLE)["data"]
    scores = data["models"]["test"]
    assert scores == data["all"]
    assert scores["selection"] == {"correct": 2, "incorrect": 0, "unknown": 0, "rate": 1}
    assert scores["dispatch"] == {"correct": 1, "incorrect": 1, "unknown": 0, "rate": 0.5}
    assert scores["acceptance"]["incorrect"] == scores["dispatches"] == scores["no_dispatch"] == 1
    assert scores["passed"] == {"correct": 0, "incorrect": 1, "unknown": 1, "rate": 0}
    assert scores["format_ok"]["rate"] == 0.5
    assert scores["no_match_format"]["rate"] == 0
    assert scores["no_match_selection"]["rate"] == scores["no_match_dispatch_observed"] == 1
    assert scores["unwanted_dispatches"] == 0
    assert scores["resources"]["input_tokens"] == {"observed": 1, "total": None}


def test_unknown_decisions_never_become_abstentions(tmp_path, study):
    row = study["rows"][1]
    del row["dispatch"]
    study["rows"] = [dict(row, decision=d, rep=i, visible=None) for i, d in enumerate(("missing", "ambiguous", "invalid"))]
    scores = report(_write(tmp_path, study), None)["all"]
    assert scores["selection"] == {"correct": 0, "incorrect": 0, "unknown": 3, "rate": None}
    assert scores["dispatch"] == {"correct": 0, "incorrect": 0, "unknown": 3, "rate": None}
    assert scores["decisions"] == {"missing": 1, "ambiguous": 1, "invalid": 1}
    assert scores["no_match"] == scores["assigned"] == 3
    assert scores["no_dispatch"] == scores["dispatches"] == scores["unwanted_dispatches"] == 0


def test_multi_target_and_retrieval_misses(tmp_path, study):
    first = study["rows"][0]
    first.update(eligible=["apply", "plan"], chosen="plan", visible=["plan"])
    first["dispatch"].update(requested="plan", resolved="plan", accepted=True)
    study["rows"] = [first, dict(first, task="miss", eligible=["apply"]),
                     dict(first, task="wrong", eligible=["apply"], visible=["plan", "apply"]),
                     dict(first, task="unknown", visible=None),
                     dict(first, task="none", eligible=[])]
    scores = report(_write(tmp_path, study), None)["all"]
    assert scores["discovery_misses"] == 1
    assert scores["selection_when_visible"]["rate"] == 0.5
    assert scores["unwanted_selections"] == scores["unwanted_dispatches"] == 1
    assert scores["confusions"] == [{"eligible": [], "chosen": "plan", "count": 1},
                                    {"eligible": ["apply"], "chosen": "plan", "count": 2}]
    assert scores["dispatch"]["rate"] == scores["selection"]["rate"] == 0.4
    assert scores["acceptance"]["rate"] == 1
    assert scores["resources"]["input_tokens"] == {"observed": 5, "total": 750}


@pytest.mark.parametrize(("resolved", "accepted", "expected"), [
    ("plan", True, 0), (None, True, None), ("apply", None, None), ("apply", False, 0), ("apply", True, 1)
])
def test_dispatch_resolution(tmp_path, study, resolved, accepted, expected):
    study["rows"][0]["dispatch"].update(resolved=resolved, accepted=accepted)
    scores = report(_write(tmp_path, study), None)["all"]
    assert scores["dispatch"]["rate"] == (1 if expected is None else (1 + expected) / 2)
    assert scores["passed"]["rate"] == 0


def test_reversals_and_positions(tmp_path, study, capsys):
    base = _write(tmp_path, study)
    first, second = study["rows"]
    first.update(chosen="plan")
    second.update(decision="selected", chosen="plan")
    study["variant"] = "new"
    study["catalog"][1].update(name="Deploy", aliases=["Publish release"], parent="plan")
    candidate = tmp_path / "new.json"
    study["rows"] = [second, first, dict(first, rep=2)]
    candidate.write_text(json.dumps(study), encoding="utf-8")
    result = invoke(capsys, "routing", "--suite", candidate, "--baseline", base)["data"]["comparison"]
    assert result["pairs"] == 2
    assert result["unpaired"] == [["publish", "test", 2]]
    assert result["selection"]["losses"] == [["publish", "test", 1], ["unrelated", "test", 1]]
    assert result["passed"]["unknown"] == [["unrelated", "test", 1]]
    change = result["switches"][0]
    assert (change["from"], change["to"], change["old_position"], change["new_position"]) == ("apply", "plan", 2, 1)
    assert report(base, str(candidate))["comparison"]["selection"]["gains"] == [
        ("publish", "test", 1), ("unrelated", "test", 1)]


def test_optional_abstention_and_changed_oracle(tmp_path, study):
    row = study["rows"][1]
    row.update(eligible=["apply"], allow_abstain=True)
    path = _write(tmp_path, study)
    assert report(path, None)["all"]["selection"]["rate"] == 1
    with pytest.raises(InputError, match="contract changed"):
        report(path, str(SAMPLE))
    study["catalog"][0]["kind"] = "skill"
    with pytest.raises(InputError, match="catalog IDs"):
        report(_write(tmp_path, study), str(SAMPLE))


@pytest.mark.parametrize("edit", [
    {"chosen": "absent"}, {"visible": ["absent"]}, {"decision": "abstain"}, {"cost_usd": float("nan")},
    {"input_tokens": -1}, {"visible": ["apply", "apply"]}, {"eligible": [], "allow_abstain": False},
])
def test_bad_row(tmp_path, study, edit):
    study["rows"][0].update(edit)
    with pytest.raises(InputError, match="study.json"):
        report(_write(tmp_path, study), None)


@pytest.mark.parametrize(("edit", "message"), [
    ({"id": "apply"}, "duplicate catalog"), ({"parent": "x"}, "unknown catalog"), ({"parent": "plan"}, "cycle")
])
def test_bad_catalog(tmp_path, study, edit, message):
    study["catalog"][0].update(edit)
    with pytest.raises(InputError, match=message):
        report(_write(tmp_path, study), None)


def test_duplicate_or_conflicting_cases(tmp_path, study):
    study["rows"][1]["task"] = "publish"
    with pytest.raises(InputError, match="duplicate routing"):
        report(_write(tmp_path, study), None)
    study["rows"][1]["rep"] = 2
    with pytest.raises(InputError, match="contract changed"):
        report(_write(tmp_path, study), None)
    with pytest.raises(InputError, match="expected a routing_study"):
        report(_write(tmp_path, None), None)


def test_rejected_unresolved_and_wrong_requests(tmp_path, study):
    row = study["rows"][0]
    study["rows"] = [
        dict(row, dispatch={"requested": "plan", "resolved": "apply", "accepted": True}),
        dict(row, rep=2, model="second", dispatch={"requested": "apply", "resolved": None, "accepted": False}),
    ]
    result = report(_write(tmp_path, study), None)["all"]
    assert result["dispatch"]["incorrect"] == 2
    assert result["no_dispatch"] == 0
    models = report(_write(tmp_path, study), None)["models"]
    assert models["second"]["acceptance"]["rate"] == 0
    assert models["test"]["acceptance"]["rate"] == 1
    assert result["acceptance"]["correct"] == 1
    study["rows"][1]["dispatch"]["requested"] = "unknown"
    with pytest.raises(InputError, match="unknown catalog ID"):
        report(_write(tmp_path, study), None)


def test_decline_with_matching_specialist_and_unpaired_grade(tmp_path, study):
    row = study["rows"][0]
    row.update(decision="abstain", visible=None, turns=3, passed=None)
    del row["chosen"]
    study["rows"][1].update(turns=2, passed=True)
    path = _write(tmp_path, study)
    data = report(path, str(SAMPLE))
    assert data["all"]["selection"]["incorrect"] == 1
    assert data["all"]["resources"]["turns"]["total"] == 5
    assert data["comparison"]["switches"][0]["new_position"] is None
    assert data["comparison"]["passed"] == {
        "gains": [], "losses": [], "unknown": [("publish", "test", 1), ("unrelated", "test", 1)]
    }
    row.update(allow_abstain=False)
    assert report(_write(tmp_path, study), str(SAMPLE))["comparison"]["selection"]["losses"] == [
        ("publish", "test", 1)]
    study["protocol"] = "other"
    with pytest.raises(InputError, match="protocol"):
        report(_write(tmp_path, study), str(SAMPLE))


def test_comparison_detects_new_unwanted_dispatch(tmp_path, study):
    study["rows"][1]["dispatch"] = {"requested": "plan", "resolved": "plan", "accepted": True}
    path = _write(tmp_path, study)
    case = ("unrelated", "test", 1)
    result = report(path, str(SAMPLE))
    assert result["all"]["unwanted_dispatches"] == 1
    assert result["comparison"]["dispatch"]["losses"] == [case]
    assert case not in result["comparison"]["dispatch"]["unknown"]
    assert report(str(SAMPLE), path)["comparison"]["dispatch"]["gains"] == [case]


def test_explicit_abstention_agrees_with_implicit_no_match_contract(tmp_path, study):
    study["rows"][1]["allow_abstain"] = True
    assert report(_write(tmp_path, study), str(SAMPLE))["comparison"]["pairs"] == 2


def test_routing_only_reports_position_switch(tmp_path, study):
    study["rows"][0]["visible"].reverse()
    data = report(_write(tmp_path, study), str(SAMPLE))["comparison"]
    assert data["switches"] == [{
        "case": ("publish", "test", 1), "from": "apply", "to": "apply",
        "before": "selected", "after": "selected", "old_position": 2, "new_position": 1,
    }]


def test_routing_only_reports_decision_switch(tmp_path, study):
    study["rows"][1]["decision"] = "missing"
    data = report(_write(tmp_path, study), str(SAMPLE))["comparison"]
    assert data["switches"] == [{
        "case": ("unrelated", "test", 1), "from": None, "to": None,
        "before": "abstain", "after": "missing", "old_position": None, "new_position": None,
    }]


def test_routing_refuses_family_only_change(tmp_path, study):
    study["rows"][0]["family"] = "release"
    with pytest.raises(InputError, match="task contract changed"):
        report(_write(tmp_path, study), str(SAMPLE))
