# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Readers of an arms run's evaluations pool answer rows only; ask rows are shown apart (expected_outcome: ask)."""

import json

import pytest

from dokimi.eval.arms_adapter import to_binary
from dokimi.report.eval_report import generate_report
from dokimi.report.single_condition_report import write_eval_report
from dokimi.eval.plugin_delta import _score_deltas
from dokimi.report.arms_report import ask_summary_lines, render_arms_report
from test_arms_adapter import _arms, _cell, _question, _scores


def _ev(qid, arm_scores, outcome=None):
    row = {"question_id": qid, "question_text": "How?",
           "scores": {a: {"aggregate": v} for a, v in arm_scores.items()}}
    if outcome is not None:
        row["expected_outcome"] = outcome
    return row


def _ask_question(qid):
    return {**_question(qid, baseline=_cell(kind="baseline"), docs=_cell(kind="docs")), "expected_outcome": "ask"}


def test_to_binary_keeps_ask_questions_stamped_in_both_payloads():
    """The pipeline saves no arms file: its answers and eval files are where an ask row is kept."""
    answers, evaluation = to_binary(_arms(
        _question("q1", baseline=_cell(kind="baseline"), docs=_cell(kind="docs")), _ask_question("k1"),
        evaluations=[_scores("q1", baseline={"aggregate": 60.0}, docs={"aggregate": 70.0}),
                     {**_scores("k1", baseline={"aggregate": 10.0}, docs={"aggregate": 90.0}),
                      "expected_outcome": "ask"}]))
    assert [(a["question_id"], a.get("expected_outcome")) for a in answers["answers"]] == [("q1", None), ("k1", "ask")]
    assert [(e["question_id"], e.get("expected_outcome"), e["with_docs"]["aggregate"])
            for e in evaluation["evaluations"]] == [("q1", None, 70.0), ("k1", "ask", 90.0)]


def test_plugin_delta_pairs_answer_rows_only():
    control = {"evaluations": [_ev("q1", {"docs": 50}), _ev("k1", {"docs": 10}, "ask")]}
    plugin = {"evaluations": [_ev("q1", {"docs": 70}), _ev("k1", {"docs": 90}, "ask")]}
    assert _score_deltas(control, plugin, ["docs"])["docs"] == {
        "n": 1, "baseline_avg_aggregate": 50.0, "plugin_avg_aggregate": 70.0, "aggregate_delta": 20.0}


def test_ask_summary_lines_name_the_count_and_each_arms_mean_and_errors():
    summary_ask = {"cells": 2, "per_arm": {"baseline": {"avg_aggregate": 20.0, "n": 2, "errors": 0},
                                           "docs": {"avg_aggregate": 80.0, "n": 1, "errors": 1}}}
    text = "\n".join(ask_summary_lines(summary_ask, ["baseline", "docs"]))
    assert "2 ask questions" in text
    assert "docs" in text and "80.0" in text and "1 error" in text


def test_arms_report_shows_the_ask_block_and_labels_ask_rows():
    data = {
        "schema_version": "arms.v1", "library_name": "lib", "model": "m", "provider": "openai",
        "arms": ["baseline", "docs"], "baseline_arm": "baseline", "total_questions": 2,
        "summary": {
            "per_arm": {"baseline": {"avg_aggregate": 60.0, "n": 1, "errors": 0, "delta_vs_baseline": None},
                        "docs": {"avg_aggregate": 70.0, "n": 1, "errors": 0, "delta_vs_baseline": 10.0}},
            "ask": {"cells": 1, "per_arm": {"baseline": {"avg_aggregate": 10.0, "n": 1, "errors": 0},
                                            "docs": {"avg_aggregate": 90.0, "n": 1, "errors": 0}}}},
        "evaluations": [_ev("q1", {"baseline": 60, "docs": 70}),
                        {**_ev("k1", {"baseline": 10, "docs": 90}, "ask"), "question_text": "Which one?"}],
    }
    text = render_arms_report(data)
    assert "Ask questions" in text and "90.0" in text
    assert "Which one? (ask)" in text


def test_model_compare_extracts_answer_rows_only():
    from dokimi.report.model_compare import extract_scores
    run = {"baseline_arm": "baseline", "evaluations": [
        _ev("q1", {"baseline": 60, "docs": 70}),
        _ev("k1", {"baseline": 10, "docs": 90}, "ask")]}
    assert [r["question_id"] for r in extract_scores(run)] == ["q1"]


def test_eval_report_names_the_ask_count_apart_from_its_statistics():
    from dokimi.report.eval_report import _ask_note
    assert _ask_note(0) == []
    assert _ask_note(1)[0].startswith("_1 ask question, graded by the ask rubric")
    assert _ask_note(2)[0].startswith("_2 ask questions")


def test_baseline_summary_leaves_ask_rows_out_of_the_means():
    from dokimi.commands.baseline import _compute_summary

    def row(qid, with_, without, outcome=None):
        r = {"question_id": qid, "question_text": "q", "with_docs": {"aggregate": with_},
             "without_docs": {"aggregate": without}, "delta": with_ - without}
        return {**r, "expected_outcome": outcome} if outcome else r

    summary = _compute_summary({"evaluations": [row("q1", 80, 60), row("k1", 10, 90, "ask")]})
    assert summary == {"n": 1, "avg_with": 80.0, "avg_without": 60.0, "avg_delta": 20.0}


def test_dashboard_product_means_leave_ask_rows_out(tmp_path):
    from test_records_readers import _dashboard

    [p] = _dashboard(tmp_path, {"library_name": "lib", "evaluations": [
        {"id": 1, "question": "How?", "with_docs": {"aggregate": 80}, "without_docs": {"aggregate": 60}},
        {"id": 2, "question": "Which?", "expected_outcome": "ask",
         "with_docs": {"aggregate": 10}, "without_docs": {"aggregate": 90}},
    ]})
    assert [q.question_id for q in p.questions] == [1]
    assert (p.avg_with_docs, p.avg_without_docs, p.avg_delta) == (80.0, 60.0, 20.0)


def test_panel_quorum_failure_on_an_ask_cell_keeps_the_ask_stamp():
    """A failed ask cell is still an ask cell: its verdict carries the ask rubric hash, not an answer cell's."""
    from dokimi.eval.ask_outcome import ASK, ASK_JUDGE_PROMPT_SHA256
    from dokimi.eval.panel import JudgePanel, JudgeVote, _verdict_to_dict

    failed = JudgeVote(role="r", model="m", provider="p", scores={}, reasoning="", aggregate=None, error="x")
    verdict = JudgePanel._aggregate(None, [failed], grounded=False, expected_outcome=ASK)
    cell = _verdict_to_dict(verdict)
    assert cell["expected_outcome"] == ASK
    assert cell["judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert cell["grounded"] is False


def test_paired_summary_counts_answer_pairs_only():
    from dokimi.eval.stats import paired_summary
    from dokimi.records import BASELINE, CONTEXT

    summary = paired_summary([_ev("q1", {CONTEXT: 80, BASELINE: 60}),
                              _ev("k1", {CONTEXT: 10, BASELINE: 90}, "ask")])
    assert (summary.paired, summary.total) == (1, 1)
    assert summary.delta_mean == 20.0


def test_regression_gate_ignores_ask_rows(tmp_path, monkeypatch, capsys):
    """An ask question's score drop must not trip the answer regression gate; no answer row moved here."""
    import json

    from dokimi.cli import build_parser
    from dokimi.commands import baseline as baseline_mod

    monkeypatch.setattr(baseline_mod, "BASELINES_DIR", tmp_path / "baselines")

    def ev(rows):
        return {"judge_provider": "p", "judge_model": "m", "run_metadata": {"answer_provider": "p",
                                                                             "answer_model": "m"},
                "evaluations": rows}

    answer = {"question_id": "q1", "question_text": "How?", "with_docs": {"aggregate": 80.0},
              "without_docs": {"aggregate": 60.0}, "delta": 20.0}
    ask_base = {"question_id": "k1", "question_text": "Which?", "expected_outcome": "ask",
                "with_docs": {"aggregate": 90.0}, "without_docs": {"aggregate": 10.0}, "delta": 80.0}
    ask_cur = {**ask_base, "with_docs": {"aggregate": 10.0}, "without_docs": {"aggregate": 10.0}, "delta": 0.0}
    (tmp_path / "base.json").write_text(json.dumps(ev([answer, ask_base])), encoding="utf-8")
    (tmp_path / "cur.json").write_text(json.dumps(ev([answer, ask_cur])), encoding="utf-8")
    parser = build_parser()
    save = parser.parse_args(["baseline", "save", "--from-eval", str(tmp_path / "base.json"), "--name", "b"])
    save.func(save)
    args = parser.parse_args(["baseline", "compare", "--baseline", "b", "--eval", str(tmp_path / "cur.json"),
                              "--max-context-drop", "5"])
    args.func(args)
    assert "No notable changes" in capsys.readouterr().out


def test_cross_judge_stored_measure_leaves_ask_rows_out():
    from dokimi.eval.cross_judge import stored_measure

    data = {"evaluations": [
        {"question_id": "q1", "scores": {"baseline": {"aggregate": 60.0}}},
        {"question_id": "k1", "expected_outcome": "ask", "scores": {"baseline": {"aggregate": 10.0}}},
    ]}
    measure = stored_measure(data)
    assert measure is not None
    assert measure.scores == {("q1", "baseline"): 60.0}


@pytest.mark.parametrize("knowledge", [False, True])
def test_eval_report_preserves_ask_scores_and_answers(tmp_path, knowledge):
    source = tmp_path / "eval" / "run.json"
    source.parent.mkdir()
    answer_file = tmp_path / "answers" / source.name
    answer_file.parent.mkdir()
    ask = {"question_id": "onedal-Q001", "question_text": "Which version?", "expected_outcome": "ask",
           "without_docs": {"aggregate": 95.0}}
    answer = {"question_id": "q1", "question_text": "How?", "with_docs": {"aggregate": 70.0},
              "without_docs": {"aggregate": 60.0}, "delta": 10.0}
    if not knowledge:
        ask.update(with_docs={"aggregate": 25.0}, delta=-70.0)
    source.write_text(json.dumps({"evaluations": [ask] if knowledge else [answer, ask]}))
    answer_file.write_text(json.dumps({"answers": [
        {"question_id": "onedal-Q001", "expected_outcome": "ask", "without_docs": {"answer": "What version?"}},
    ]}))
    out = tmp_path / "report.md"
    (write_eval_report if knowledge else generate_report)(str(source), str(out))
    text = out.read_text()
    answer_section, ask_section = text.split("## Ask questions (own rubric)")
    assert "Which version?" not in answer_section
    assert "| Baseline | 1 | 95.0 |" in ask_section
    assert "Which version?" in ask_section
    if knowledge:
        assert "Knowledge Report" in text
        assert "Context arm" not in ask_section
    else:
        assert "| **All** | 1 | 70.0 | 60.0 | **+10.0** |" in answer_section
        assert "| Context arm | 1 | 25.0 |" in ask_section
    sidecar = json.loads(out.with_suffix(".qa.json").read_text())
    assert sidecar["count"] == (1 if knowledge else 2)
    saved_ask = sidecar["records"][-1]
    assert saved_ask["source"] == "static"
    assert saved_ask["expected_outcome"] == "ask"
    assert saved_ask["without_docs_score"] == 95.0
    assert saved_ask["without_docs_answer"] == "What version?"
    if not knowledge:
        assert "expected_outcome" not in sidecar["records"][0]


def test_ask_console_counts_and_plugin_warning(capsys):
    from dokimi.commands.arms import _print_ask_block
    from dokimi.commands.evaluate import _print_panel_summary
    from dokimi.eval.plugin_delta import _warnings

    _print_ask_block({"arms": ["baseline"], "summary": {"ask": {
        "cells": 1, "per_arm": {"baseline": {"avg_aggregate": 95.0, "n": 1, "errors": 0}},
    }}})
    assert "1 ask question" in capsys.readouterr().out
    ask = _ev("k1", {"baseline": 95}, "ask")
    _print_panel_summary([ask])
    assert "Ask questions left out (graded by the ask rubric): 1" in capsys.readouterr().out
    control = {"evaluations": [ask]}
    assert _warnings(control, control) == [
        "1 ask question(s) left out of the plugin delta: graded by the ask rubric, not paired",
    ]


def test_model_compare_excludes_ask_rows_with_legacy_inline_evaluations():
    from dokimi.report.model_compare import extract_scores

    answer = {"question_id": "q1", "arms": {"baseline": {"evaluation": {"aggregate_score": 60}},
                                          "docs": {"evaluation": {"aggregate_score": 70}}}}
    ask = {"question_id": "k1", "expected_outcome": "ask", "arms": {
        "baseline": {"evaluation": {"aggregate_score": 10}},
        "docs": {"evaluation": {"aggregate_score": 90}},
    }}
    rows = extract_scores({"baseline_arm": "baseline", "answers": [answer, ask]})
    assert [(row["question_id"], row["delta"]) for row in rows] == [("q1", 10)]


@pytest.mark.parametrize("writer", [generate_report, write_eval_report])
def test_ask_from_another_library_preserves_the_answer_prefix(tmp_path, writer):
    source = tmp_path / "eval.json"
    rows = [{"question_id": "other-Q001", "question_text": "Which?", "expected_outcome": "ask"},
            {"question_id": "onedal-Q001", "question_text": "How?"}]
    source.write_text(json.dumps({"run_intent": "knowledge", "evaluations": rows}))
    out = tmp_path / "report.md"
    writer(str(source), str(out))
    answer = json.loads(out.with_suffix(".qa.json").read_text())["records"][1]
    assert answer["source"] == "static"


def _binary(qid, with_docs, without_docs, outcome=None):
    row = {"question_id": qid, "question_text": "How?",
           "with_docs": {"aggregate": with_docs}, "without_docs": {"aggregate": without_docs}}
    if outcome is not None:
        row["expected_outcome"] = outcome
    return row


def test_report_generate_trust_verdict_is_the_verdict_of_the_answer_rows():
    from dokimi.report.generator import ReportGenerator

    def trust(rows):
        report = ReportGenerator().generate_report({"evaluations": rows}, {"questions": []}, output_format="json")
        return json.loads(report)["trust"]

    answers = [_binary(f"q{i}", 80.0, 70.0) for i in range(10)]
    mixed = trust(answers + [_binary(f"k{i}", 0.0, 0.0, "ask") for i in range(10)])
    assert mixed["trusted"] is True
    assert mixed == trust(answers)


def test_arm_summary_interactions_are_over_answer_rows_only():
    from dokimi.eval.arm_runner import ArmRunner
    from dokimi.treatments import BaselineTreatment

    runner = ArmRunner([BaselineTreatment(name) for name in ("baseline", "a", "b", "a+b")])
    answers = [_ev(f"q{i}", {"baseline": 50.0 + i, "a": 60.0 + i, "b": 55.0 + i, "a+b": 70.0 + i % 3})
               for i in range(8)]
    asks = [_ev(f"k{i}", {"baseline": 0.0, "a": 0.0, "b": 0.0, "a+b": 100.0}, "ask") for i in range(8)]
    mixed = runner._summarize(answers + asks, "baseline")
    assert mixed["interactions"]
    assert mixed["interactions"] == runner._summarize(answers, "baseline")["interactions"]
