"""Readers of an arms run's evaluations pool answer rows only; ask rows are shown apart (expected_outcome: ask)."""

from dokimi.eval.arms_adapter import to_binary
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


def test_to_binary_leaves_ask_questions_out_of_both_payloads():
    answers, evaluation = to_binary(_arms(
        _question("q1", baseline=_cell(kind="baseline"), docs=_cell(kind="docs")), _ask_question("k1"),
        evaluations=[_scores("q1", baseline={"aggregate": 60.0}, docs={"aggregate": 70.0}),
                     {**_scores("k1", baseline={"aggregate": 10.0}, docs={"aggregate": 90.0}),
                      "expected_outcome": "ask"}]))
    assert [a["question_id"] for a in answers["answers"]] == ["q1"]
    assert [e["question_id"] for e in evaluation["evaluations"]] == ["q1"]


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
