# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo report` and `repo compare` exit 2 with a message, not a traceback, on a corrupt cell file."""

from __future__ import annotations

import json
import math

import pytest

from dokimi.repos.report import _SAFE_MAGNITUDE, CellFileError, refuse_mixed_executions
from repo_eval_fixture import cli_parser
from tests.cli_refusal import refusal


def _batch(tmp_path, name: str, files: dict[str, bytes]):
    batch = tmp_path / name
    for rel, content in files.items():
        path = batch / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return batch


def _run(*argv: str) -> None:
    args = cli_parser().parse_args(["repo", *argv])
    args.func(args)


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} in the JSON output")


_CORRUPT = [
    pytest.param(b"{not json", id="not-json"),
    pytest.param(b"\xff\xfe", id="not-utf8"),
    pytest.param(b"[1, 2]", id="not-an-object"),
]


@pytest.mark.parametrize("content", _CORRUPT)
def test_report_exits_2_naming_a_corrupt_result_file(tmp_path, capsys, content):
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": content})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    err = capsys.readouterr().err
    assert str(batch / "t__a__m__r1" / "result.json") in err
    assert "Traceback" not in err


@pytest.mark.parametrize("content", _CORRUPT)
def test_compare_exits_2_naming_a_corrupt_result_file(tmp_path, capsys, content):
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": content})
    with refusal() as exc:
        _run("compare", str(batch), "--baseline", "a")
    assert exc.code == 2
    assert str(batch / "t__a__m__r1" / "result.json") in capsys.readouterr().err


def test_report_exits_2_naming_a_corrupt_unsupported_file(tmp_path, capsys):
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/unsupported.json": b"{not json"})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert str(batch / "t__a__m__r1" / "unsupported.json") in capsys.readouterr().err


@pytest.mark.parametrize("content", [b"{not json", b"{}", b'{"cells": 3}', b'{"cells": [1]}'])
def test_report_exits_2_naming_a_corrupt_plan_file(tmp_path, capsys, content):
    batch = _batch(tmp_path, "b1", {"_eval/plan.json": content})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert str(batch / "_eval" / "plan.json") in capsys.readouterr().err


def test_report_still_reads_an_empty_batch(tmp_path, capsys):
    batch = _batch(tmp_path, "b1", {"_eval/plan.json": json.dumps({"cells": []}).encode()})
    _run("report", str(batch), "--json")
    assert json.loads(capsys.readouterr().out)["data"]["rows"] == []


_NO_GRADE = [
    pytest.param(b"{}", id="empty"),
    pytest.param(b'{"grade": null}', id="null"),
    pytest.param(b'{"grade": []}', id="list"),
    pytest.param(b'{"grade": {"score_only": false}, "task": "t", "arm": "a", "model": "m"}', id="no-status"),
    pytest.param(b'{"grade": {"status": "ok"}}', id="status-only"),
]


@pytest.mark.parametrize("content", _NO_GRADE)
@pytest.mark.parametrize("argv", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_a_result_file_without_a_usable_grade_exits_2(tmp_path, capsys, argv, content):
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": content})
    with refusal() as exc:
        _run(argv[0], str(batch), *argv[1:])
    assert exc.code == 2
    err = capsys.readouterr().err
    assert f"{batch / 't__a__m__r1' / 'result.json'} has no usable `grade`" in err
    assert "Traceback" not in err


_GOOD = {"grade": {"status": "ok", "score_only": False, "success": True}, "task": "t", "arm": "a", "model": "m",
         "agent": {"timed_out": False, "is_error": False, "over_budget": False, "cost_usd": 0.1, "num_turns": 2}}

_BAD_FIELDS = [
    pytest.param("agent", None, id="missing-agent"),
    pytest.param("agent", [], id="agent-not-a-dict"),
    pytest.param("agent", {"timed_out": False}, id="agent-missing-keys"),
    pytest.param("task", None, id="missing-task"),
    pytest.param("arm", None, id="missing-arm"),
    pytest.param("model", None, id="missing-model"),
    pytest.param("task", 3, id="task-not-a-string"),
    pytest.param("grade", {"status": "ok", "success": True}, id="grade-without-score-only"),
    pytest.param("grade", {"status": "ok", "score_only": False}, id="grade-without-success"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": "0.1"}, id="cost-a-string"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": True}, id="cost-a-bool"),
    pytest.param("grade", {**_GOOD["grade"], "score": True}, id="grade-score-a-bool"),
    pytest.param("grade", {**_GOOD["grade"], "score": "1"}, id="grade-score-a-string"),
    pytest.param("grade", {**_GOOD["grade"], "score_only": "false", "score": 1.0}, id="grade-score-only-a-string"),
    pytest.param("score_max", True, id="score-max-a-bool"),
    pytest.param("agent", {**_GOOD["agent"], "num_turns": 10**400}, id="num-turns-overflows"),
    pytest.param("agent", {**_GOOD["agent"], "num_turns": "3"}, id="num-turns-a-string"),
    pytest.param("agent", {**_GOOD["agent"], "input_tokens": True}, id="input-tokens-a-bool"),
    pytest.param("skills", [], id="skills-not-a-mapping"),
    pytest.param("host_fingerprint", {}, id="host-fingerprint-an-object"),
    pytest.param("host_fingerprint", [], id="host-fingerprint-a-list"),
    pytest.param("host_fingerprint", 5, id="host-fingerprint-a-number"),
    pytest.param("host_match", [], id="host-match-a-list"),
    pytest.param("host_match", {"met": False}, id="host-match-no-fields"),
    pytest.param("host_match", {"met": "no", "fields": []}, id="host-match-met-a-string"),
    pytest.param("host_match", {"met": False, "fields": [{"field": 42, "met": False}]}, id="host-match-field-a-number"),
    pytest.param("host_match", {"met": False, "fields": [{"field": "min_cpus", "met": "no"}]},
                 id="host-match-field-met-a-string"),
    pytest.param("skills", {"measured": True, "expected_skill": "s"}, id="skills-no-skill-invoked"),
    pytest.param("skills", {"measured": True}, id="skills-measured-no-skill-invoked"),
    pytest.param("skills", {"measured": True, "expected_skill": "s", "skill_invoked": True},
                 id="skills-expected-no-selected-correct"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": 10**308}, id="cost-at-10-to-the-308"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": -1e308}, id="cost-at-minus-1e308"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": math.nextafter(_SAFE_MAGNITUDE, math.inf)},
                 id="cost-just-above-the-bound"),
    pytest.param("agent", {**_GOOD["agent"], "cost_usd": -math.nextafter(_SAFE_MAGNITUDE, math.inf)},
                 id="cost-just-below-the-negative-bound"),
    pytest.param("agent", {**_GOOD["agent"], "output_tokens": "1"}, id="output-tokens-a-string"),
    pytest.param("agent", {**_GOOD["agent"], "cache_read_tokens": True}, id="cache-read-tokens-a-bool"),
    pytest.param("agent", {**_GOOD["agent"], "cache_write_tokens": "1"}, id="cache-write-tokens-a-string"),
    pytest.param("grade", {"status": "ok", "score_only": True, "success": True}, id="score-only-without-score"),
    pytest.param("skills", {"expected_skill": "s", "skill_invoked": True},
                 id="skills-without-measured-no-selected-correct"),
    pytest.param("agent", {**_GOOD["agent"], "num_turns": 10**308}, id="num-turns-at-10-to-the-308"),
]


@pytest.mark.parametrize("key, value", _BAD_FIELDS)
@pytest.mark.parametrize("argv", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_a_result_file_without_usable_agent_task_arm_or_model_exits_2(tmp_path, capsys, argv, key, value):
    rec = {k: v for k, v in _GOOD.items() if k != key}
    if value is not None:
        rec[key] = value
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    with refusal() as exc:
        _run(argv[0], str(batch), *argv[1:])
    assert exc.code == 2
    err = capsys.readouterr().err
    assert f"{batch / 't__a__m__r1' / 'result.json'} has no usable `{key}`" in err
    assert "Traceback" not in err


_SKILLS_ACCEPTED = [
    pytest.param({"measured": False}, {}, id="unmeasured"),
    pytest.param({}, {}, id="empty"),
    pytest.param({"skill_invoked": True}, {"skill_invoked": 1}, id="no-measured-key"),
    pytest.param({"measured": True, "skill_invoked": True}, {"skill_invoked": 1}, id="measured-no-expected-skill"),
    pytest.param({"measured": True, "expected_skill": "s", "skill_invoked": True, "skill_selected_correct": True},
                 {"skill_expected": 1, "skill_selected_correct": 1}, id="measured-expected-skill"),
]


@pytest.mark.parametrize("skills, shown", _SKILLS_ACCEPTED)
def test_a_valid_skills_block_is_accepted_by_repo_report(tmp_path, capsys, skills, shown):
    rec = {**_GOOD, "skills": skills}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    _run("report", str(batch), "--json")
    row = json.loads(capsys.readouterr().out)["data"]["rows"][0]
    if skills and skills.get("measured", True):
        assert {k: row[k] for k in shown} == shown
        if "skill_expected" not in shown:
            assert "skill_expected" not in row
    else:
        assert "skill_measured" not in row


_NUMBERS_ACCEPTED = [pytest.param(_SAFE_MAGNITUDE, id="at-the-bound"), pytest.param(-_SAFE_MAGNITUDE, id="at-minus-the-bound"),
                     pytest.param(1e100, id="large-but-within-the-bound")]


@pytest.mark.parametrize("cost", _NUMBERS_ACCEPTED)
def test_a_cost_at_the_bound_is_accepted(tmp_path, capsys, cost):
    rec = {**_GOOD, "agent": {**_GOOD["agent"], "cost_usd": cost}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    _run("report", str(batch), "--json")
    assert json.loads(capsys.readouterr().out)["data"]["rows"]


def _three_task_batch(tmp_path, cost_a, cost_b):
    files = {}
    for task in ("t1", "t2", "t3"):
        for arm, cost in (("a", cost_a), ("b", cost_b)):
            rec = {**_GOOD, "task": task, "arm": arm, "agent": {**_GOOD["agent"], "cost_usd": cost}}
            files[f"{task}__{arm}__m__r1/result.json"] = json.dumps(rec).encode()
    return _batch(tmp_path, "b1", files)


@pytest.mark.parametrize("cost", [1e154, 1e300])
@pytest.mark.parametrize("cmd", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_deltas_that_would_overflow_when_squared_are_rejected_with_a_message(tmp_path, capsys, cmd, cost):
    batch = _three_task_batch(tmp_path, cost, -cost)
    with refusal() as exc:
        _run(cmd[0], str(batch), *cmd[1:])
    assert exc.code == 2
    assert "has no usable `agent`" in capsys.readouterr().err


@pytest.mark.parametrize("cmd", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_deltas_at_the_bound_compare_without_overflow(tmp_path, capsys, cmd):
    batch = _three_task_batch(tmp_path, _SAFE_MAGNITUDE, -_SAFE_MAGNITUDE)
    _run(cmd[0], str(batch), *cmd[1:], "--json")
    assert json.loads(capsys.readouterr().out, parse_constant=_no_constant)


def test_a_result_file_with_a_score_task_and_no_score_only_is_accepted(tmp_path, capsys):
    rec = {**_GOOD, "score_task": False, "grade": {"status": "ok", "score": 1.0, "success": True},
           "agent": {**_GOOD["agent"], "cost_usd": None}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    _run("report", str(batch), "--json")
    assert json.loads(capsys.readouterr().out)["data"]["rows"][0]["cost_unknown"] == 1


def test_a_deeply_nested_result_file_exits_2_naming_the_file(tmp_path, capsys):
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": b"[" * 100000})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    err = capsys.readouterr().err
    assert str(batch / "t__a__m__r1" / "result.json") in err and "Traceback" not in err


def test_an_unreadable_result_file_exits_2_naming_the_file(tmp_path, capsys):
    batch = _batch(tmp_path, "b1", {})
    (batch / "t__a__m__r1" / "result.json").mkdir(parents=True)  # a directory where the file belongs
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    err = capsys.readouterr().err
    assert f"cannot read {batch / 't__a__m__r1' / 'result.json'}" in err and "Traceback" not in err


@pytest.mark.parametrize("key", ["timed_out", "is_error", "over_budget", "cost_usd", "num_turns"])
def test_a_result_file_missing_an_agent_key_exits_2(tmp_path, capsys, key):
    agent = {k: v for k, v in _GOOD["agent"].items() if k != key}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps({**_GOOD, "agent": agent}).encode()})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert "has no usable `agent`" in capsys.readouterr().err


def test_a_result_file_without_grade_status_exits_2(tmp_path, capsys):
    grade = {k: v for k, v in _GOOD["grade"].items() if k != "status"}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps({**_GOOD, "grade": grade}).encode()})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert "has no usable `grade`" in capsys.readouterr().err


@pytest.mark.parametrize("cost", ["NaN", "Infinity", "-Infinity", "1e999", "9" * 400])
@pytest.mark.parametrize("cmd", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_a_result_file_with_a_non_finite_cost_exits_2(tmp_path, capsys, cmd, cost):
    text = json.dumps(_GOOD).replace("0.1", cost)
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": text.encode()})
    with refusal() as exc:
        _run(cmd[0], str(batch), *cmd[1:])
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "has no usable `agent`" in err and "Traceback" not in err


def test_a_score_task_result_file_without_grade_score_exits_2(tmp_path, capsys):
    rec = {**_GOOD, "score_task": True, "grade": {"status": "ok", "success": True}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert "has no usable `grade`" in capsys.readouterr().err


def test_a_score_task_result_file_with_a_null_grade_score_is_accepted(tmp_path, capsys):
    rec = {**_GOOD, "score_task": True, "grade": {"status": "grader_failure", "score": None, "success": False}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    _run("report", str(batch), "--json")
    assert json.loads(capsys.readouterr().out)["data"]["rows"]


@pytest.mark.parametrize("value", ["false", 0, None, []])
def test_a_result_file_with_a_non_bool_score_task_exits_2(tmp_path, capsys, value):
    rec = {**_GOOD, "score_task": value, "grade": {"status": "ok", "score": 1.0, "success": True}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert "has no usable `score_task`" in capsys.readouterr().err


def test_a_score_task_result_file_without_grade_success_exits_2(tmp_path, capsys):
    rec = {**_GOOD, "score_task": True, "grade": {"status": "ok", "score": 1.0}}
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode()})
    with refusal() as exc:
        _run("report", str(batch))
    assert exc.code == 2
    assert "has no usable `grade`" in capsys.readouterr().err


def _two_arm_batch(tmp_path, rec):
    return _batch(tmp_path, "b1", {"t__a__m__r1/result.json": json.dumps(rec).encode(),
                                   "t__b__m__r1/result.json": json.dumps({**rec, "arm": "b"}).encode()})


_CMDS = pytest.mark.parametrize("cmd", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])


@_CMDS
def test_a_cell_shape_the_checks_miss_exits_2_naming_the_cell(tmp_path, capsys, monkeypatch, cmd):
    from dokimi.repos import report

    monkeypatch.setattr(report, "_check_cell", lambda path, rec: None)
    batch = _two_arm_batch(tmp_path, {**_GOOD, "grade": "x"})
    with refusal() as exc:
        _run(cmd[0], str(batch), *cmd[1:])
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "t__a__m__r1" in err and "result.json" in err and "unexpected shape" in err


@_CMDS
@pytest.mark.parametrize("exc", [KeyError("k"), TypeError("t"), AttributeError("a"), OverflowError("o"), ValueError("v")],
                         ids=lambda e: type(e).__name__)
def test_each_cell_shape_error_exits_2_naming_the_cell(tmp_path, capsys, monkeypatch, cmd, exc):
    from dokimi.repos import compare_values, report

    def boom(recs):
        raise exc

    monkeypatch.setattr(report, "process_means", boom)
    monkeypatch.setattr(compare_values, "process_lists", boom)  # the compare path reads process counts here
    batch = _two_arm_batch(tmp_path, _GOOD)
    with refusal() as raised:
        _run(cmd[0], str(batch), *cmd[1:])
    assert raised.code == 2
    err = capsys.readouterr().err
    assert "t__a__m__r1" in err and f"unexpected shape ({type(exc).__name__}" in err


@pytest.mark.parametrize("target", ["pass_hat", "order_distance"])
def test_an_error_in_compare_statistics_is_not_reported_as_a_bad_cell(tmp_path, monkeypatch, target):
    from dokimi.repos import compare_values

    def boom(*args):
        raise KeyError("a defect, not a cell")

    monkeypatch.setattr(compare_values, target, boom)
    batch = _two_arm_batch(tmp_path, _GOOD)
    with pytest.raises(KeyError, match="a defect, not a cell"):
        _run("compare", str(batch), "--baseline", "a", "--pass-k", "1", "--path-stability")


@_CMDS
@pytest.mark.parametrize("score", ["NaN", "Infinity", "-Infinity", "1e200", pytest.param("9" * 400, id="400-digits")])
def test_a_stored_unmeasurable_score_is_read_as_a_grader_failure(tmp_path, capsys, cmd, score):
    rec = {**_GOOD, "score_task": True, "grade": {"status": "graded", "score_only": True, "success": None,
                                                  "score": 0.5, "reasons": []}}
    text = json.dumps(rec).replace("0.5", score)
    batch = _batch(tmp_path, "b1", {"t__a__m__r1/result.json": text.encode(),
                                    "t__b__m__r1/result.json": json.dumps({**rec, "arm": "b"}).encode()})
    _run(cmd[0], str(batch), *cmd[1:], "--json")
    out = json.loads(capsys.readouterr().out, parse_constant=_no_constant)["data"]
    if cmd[0] == "report":
        row = next(r for r in out["rows"] if r["arm"] == "a")
        assert row["grader_failures"] == 1 and row["score"] == 0.0
    else:
        row = next(r for r in out["comparisons"] if r["measure"] == "score")
        assert (row["baseline_mean"], row["treatment_mean"]) == (0.0, 0.5)



def _huge_in_t0(huge, files_for):
    """Three tasks, arms a and b; arm a's value in task t0 is ``huge``, every other value is the task index."""
    files = {}
    for i in range(3):
        for arm in ("a", "b"):
            value = "HUGE" if (i, arm) == (0, "a") else i
            for rel, rec in files_for(f"t{i}", arm, value).items():
                files[f"t{i}__{arm}__m__r1/{rel}"] = json.dumps(rec).replace('"HUGE"', huge).encode()
    return files


_HUGE = pytest.mark.parametrize("huge", ["1e200", pytest.param("9" * 400, id="400-digits")])


@_CMDS
@_HUGE
def test_a_process_counter_beyond_the_bound_is_left_out(tmp_path, capsys, cmd, huge):
    files = _huge_in_t0(huge, lambda task, arm, value: {"result.json": {
        **_GOOD, "task": task, "arm": arm, "process": {"counters": {"x": value}}}})
    _run(cmd[0], str(_batch(tmp_path, "b1", files)), *cmd[1:], "--json")
    out = json.loads(capsys.readouterr().out, parse_constant=_no_constant)["data"]
    if cmd[0] == "report":
        rows = {r["task"]: r for r in out["rows"] if r["arm"] == "a"}
        assert "counter:x" not in rows["t0"].get("process", {}) and rows["t1"]["process"]["counter:x"] == 1.0
    else:
        row = next(r for r in out["comparisons"] if r["measure"] == "counter:x")
        assert [t["task"] for t in row["tasks"]] == ["t1", "t2"]


@_HUGE
def test_a_grade_metric_beyond_the_bound_is_left_out(tmp_path, capsys, huge):
    files = _huge_in_t0(huge, lambda task, arm, value: {"result.json": {**_GOOD, "task": task, "arm": arm},
                                                         "grade.json": {"metrics": {"m1": value}}})
    files["t1__b__m__r1/grade.json"] = b"[" * 100000  # a grade.json too deep to read has no metrics
    _run("compare", str(_batch(tmp_path, "b1", files)), "--baseline", "a", "--metric", "m1", "--json")
    out = json.loads(capsys.readouterr().out, parse_constant=_no_constant)["data"]
    row = next(r for r in out["comparisons"] if r["measure"] == "metric:m1")
    assert [t["task"] for t in row["tasks"]] == ["t2"]


def test_compare_with_a_baseline_no_cell_matches_exits_2_naming_it(tmp_path, capsys):
    # An unusable --baseline is an input refusal (exit 2), not a failed gate (exit 1).
    batch = _two_arm_batch(tmp_path, _GOOD)
    with refusal() as exc:
        _run("compare", str(batch), "--baseline", "nosucharm")
    assert exc.code == 2
    assert "no finished cell matches the baseline 'nosucharm'" in capsys.readouterr().err


@pytest.mark.parametrize("batch_value", [None, [], 3], ids=["null", "list", "number"])
@pytest.mark.parametrize("argv", [("report",), ("compare", "--baseline", "a")], ids=["report", "compare"])
def test_a_result_file_with_a_batch_that_is_not_a_string_exits_2(tmp_path, capsys, argv, batch_value):
    files = {"t__a__m__r1/result.json": json.dumps({**_GOOD, "batch": batch_value}).encode(),
             "t__a__m__r2/result.json": json.dumps({**_GOOD, "batch": "b1"}).encode()}
    batch = _batch(tmp_path, "b1", files)
    with refusal() as exc:
        _run(argv[0], str(batch), *argv[1:])
    assert exc.code == 2
    err = capsys.readouterr().err
    assert f"{batch / 't__a__m__r1' / 'result.json'} has no usable `batch`" in err
    assert "Traceback" not in err


def test_a_batch_directory_that_cannot_be_listed_exits_2_naming_it_not_reading_as_empty(tmp_path, capsys):
    """#1507: `repo report` of a batch at mode 111 does not report the started cell as nothing."""
    from dokimi.repos.report import load_cells, load_unsupported
    from tests.unlistable_dir import unlistable

    batch = _batch(tmp_path, "b1", {"cell1/meta.json": b"{}", "cell2/unsupported.json": b"{}"})
    assert load_cells(batch) == ([], ["cell1"])
    assert [c["cell"] for c in load_unsupported(batch)] == ["cell2"]
    assert load_cells(tmp_path / "missing") == ([], []) and load_unsupported(tmp_path / "missing") == []
    with unlistable(batch):
        for load in (load_cells, load_unsupported):
            with pytest.raises(CellFileError, match=f"cannot list {batch}: Permission denied"):
                load(batch)
        with refusal() as exc:
            _run("report", str(batch))
    assert exc.code == 2 and f"cannot list {batch}: Permission denied" in capsys.readouterr().err


@pytest.mark.parametrize("batch, starts", [("b7", "b7: the cells of arm a, model m ran with"),
                                           ("", "WHERE: the cells of arm a, model m ran with")])
def test_the_mixed_execution_refusal_starts_with_the_batch_name_or_else_where(batch, starts):
    cells = [{"batch": batch, "arm": "a", "model": "m", "execution": {"id": ran}} for ran in ("e1", "e2")]
    with pytest.raises(CellFileError) as exc:
        refuse_mixed_executions(cells, "WHERE")
    assert str(exc.value).startswith(starts)
