# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`report generate`: an unreadable or invalid eval file exits 1 with a message."""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from tests.cli_refusal import refusal

ONE_EVALUATION = json.dumps({"evaluations": [
    {"question_id": "q1", "question_text": "How?", "with_docs": {"aggregate": 80.0},
     "without_docs": {"aggregate": 60.0}, "delta": 20.0}]})


def _generate(tmp_path, eval_path, fmt="markdown"):
    questions = tmp_path / "questions.json"
    questions.write_text('{"questions": []}', encoding="utf-8")
    args = build_parser().parse_args([
        "report", "generate", "--product", "p", "--eval", str(eval_path),
        "--questions", str(questions), "--output", str(tmp_path / "r.md"), "--format", fmt,
    ])
    args.func(args)


def _err(tmp_path, eval_path, capsys, fmt="markdown", code=2):
    with refusal() as exc:
        _generate(tmp_path, eval_path, fmt)
    assert exc.code == code
    return capsys.readouterr().err


def test_a_missing_eval_file_is_reported_as_unreadable(tmp_path, capsys):
    missing = tmp_path / "missing.json"
    assert f"Error: --eval {missing}: No such file or directory" in _err(tmp_path, missing, capsys)


def test_a_directory_as_eval_is_reported_as_unreadable(tmp_path, capsys):
    assert f"Error: --eval {tmp_path}: Is a directory" in _err(tmp_path, tmp_path, capsys)


@pytest.mark.parametrize("text, reason", [("", "Expecting value"), ("{not json", "Expecting property name")])
def test_an_eval_file_that_is_not_json_is_reported_as_invalid_json(tmp_path, capsys, text, reason):
    bad = tmp_path / "bad.json"
    bad.write_text(text, encoding="utf-8")
    assert f"Error: --eval {bad}: {reason}" in _err(tmp_path, bad, capsys)


def test_a_non_utf8_eval_file_is_reported_as_invalid_utf8_json(tmp_path, capsys):
    binary = tmp_path / "bin.json"
    binary.write_bytes(bytes([0xFF, 0xFE]))
    assert f"Error: --eval {binary}: 'utf-8' codec can't decode" in _err(tmp_path, binary, capsys)


@pytest.mark.parametrize("text", ["[1, 2]", "null", "5", '"x"'])
def test_eval_json_that_is_not_an_object_is_rejected(tmp_path, capsys, text):
    bad = tmp_path / "notobj.json"
    bad.write_text(text, encoding="utf-8")
    assert f"Error: {bad} must hold a JSON object" in _err(tmp_path, bad, capsys)


@pytest.mark.parametrize("target", ["is_a_directory", "parent_is_a_file"])
def test_an_unwritable_output_exits_2_naming_the_path(tmp_path, capsys, monkeypatch, target):
    monkeypatch.setattr("dokimi.report.ReportGenerator.generate_report", lambda self, **kw: "report")
    ev = tmp_path / "ev.json"
    ev.write_text(ONE_EVALUATION, encoding="utf-8")
    questions = tmp_path / "questions.json"
    questions.write_text('{"questions": []}', encoding="utf-8")
    if target == "is_a_directory":
        out = tmp_path / "out.md"
        out.mkdir()
    else:
        (tmp_path / "blocker").write_text("x", encoding="utf-8")
        out = tmp_path / "blocker" / "out.md"
    args = build_parser().parse_args([
        "report", "generate", "--product", "p", "--eval", str(ev),
        "--questions", str(questions), "--output", str(out),
    ])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    assert f"Error: cannot write {out}" in capsys.readouterr().err


@pytest.mark.parametrize("evaluations", ["null", "5"])
def test_non_list_evaluations_exit_2_with_its_path(tmp_path, capsys, evaluations):
    bad = tmp_path / "evd.json"
    bad.write_text(f'{{"evaluations": {evaluations}}}', encoding="utf-8")
    assert f"{bad} evaluations: expected a list of records" in _err(tmp_path, bad, capsys)


@pytest.mark.parametrize("fmt", ["markdown", "json"])  # json never crashed: refused all the same
@pytest.mark.parametrize("text", ['{"evaluations": []}', "{}", "[]"])
def test_an_eval_with_no_evaluations_exits_1_and_writes_no_report(tmp_path, capsys, text, fmt):
    empty = tmp_path / "empty.json"
    empty.write_text(text, encoding="utf-8")
    err = _err(tmp_path, empty, capsys, fmt, code=1)  # a run that judged nothing failed: a verdict, not a bad flag
    assert err == f"Error: --eval {empty} holds no evaluations\n"
    assert not (tmp_path / "r.md").exists()


def test_an_eval_with_one_evaluation_writes_the_report(tmp_path):
    ev = tmp_path / "ev.json"
    ev.write_text(ONE_EVALUATION, encoding="utf-8")
    _generate(tmp_path, ev)
    report = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "**Total Questions:** 1" in report
    assert "| 100% |" in report  # the one record's diagnosis is the failure analysis' whole total


def test_generate_writes_a_lone_surrogate_in_a_question_text_as_a_question_mark(tmp_path):
    ev = tmp_path / "ev.json"
    ev.write_text(ONE_EVALUATION.replace("How?", "n\\ud800"), encoding="utf-8")
    _generate(tmp_path, ev)
    assert "n?" in (tmp_path / "r.md").read_text(encoding="utf-8")


def test_summary_writes_a_lone_surrogate_in_a_subject_as_a_question_mark(tmp_path, monkeypatch):
    summary = {"overall": "pass", "checks": [], "spent_usd": None,
               "subjects": [{"subject": "n\ud800", "verdicts": {"k": "pass"}, "findings": []}]}
    monkeypatch.setattr("dokimi.report.summary.summarize", lambda paths: summary)
    out = tmp_path / "out" / "s.md"
    src = tmp_path / "x.json"
    src.write_text("{}", encoding="utf-8")  # an input that exists: the refusal of absent inputs runs first
    args = build_parser().parse_args(["report", "summary", str(src), "--out", str(out)])
    args.func(args)
    assert "n?" in out.read_text(encoding="utf-8")


def test_summary_out_naming_a_directory_exits_2_with_a_message(tmp_path, monkeypatch, capsys):
    summary = {"overall": "pass", "checks": [], "spent_usd": None, "subjects": []}
    monkeypatch.setattr("dokimi.report.summary.summarize", lambda paths: summary)
    out = tmp_path / "taken"
    out.mkdir()
    src = tmp_path / "x.json"
    src.write_text("{}", encoding="utf-8")
    args = build_parser().parse_args(["report", "summary", str(src), "--out", str(out)])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    assert f"Error: cannot write {out}" in capsys.readouterr().err


def test_the_failure_analysis_shows_n_a_rates_for_zero_evaluations():
    """The pipeline reports straight from its own run, which can judge no answers."""
    from dokimi.report.generator import ReportGenerator

    md = ReportGenerator().generate_report({"evaluations": []}, {"questions": []})
    rows = [line for line in md.split("## Failure Analysis")[1].splitlines() if line.startswith("| ")]
    assert len(rows) > 1 and all(" | 0 | n/a | " in row for row in rows[1:])


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_generate_unreadable_questions_exits_2_naming_the_path(tmp_path, capsys, kind):
    ev = tmp_path / "ev.json"
    ev.write_text(ONE_EVALUATION, encoding="utf-8")
    qs = tmp_path / "nope.json"
    if kind == "directory":
        qs.mkdir()
    args = build_parser().parse_args([
        "report", "generate", "--product", "p", "--eval", str(ev),
        "--questions", str(qs), "--output", str(tmp_path / "r.md"),
    ])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: cannot read ") and str(qs) in err
    assert "Traceback" not in err


def test_report_eval_unwritable_out_exits_2_naming_the_path(tmp_path, capsys):
    ev = tmp_path / "ev.json"
    ev.write_text('{"evaluations": []}', encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "r.md"
    args = build_parser().parse_args([
        "report", "eval", "--product", "P", "--eval", str(ev), "--out", str(out),
    ])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: cannot write ") and str(out) in err


def test_model_compare_unwritable_out_exits_2_naming_the_path(tmp_path, capsys):
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"baseline_arm": "baseline", "evaluations": [
        {"question_id": f"q{i}", "question_text": "q", "category": "", "difficulty": "easy",
         "persona": "", "scores": {"baseline": {"aggregate": 50.0}, "docs": {"aggregate": 60.0}}}
        for i in range(3)
    ]}), encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "x.md"
    args = build_parser().parse_args([
        "report", "model-compare", "--regular-runs", str(run), "--run-ids", "a", "--out", str(out),
    ])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: cannot write ") and str(out) in err
