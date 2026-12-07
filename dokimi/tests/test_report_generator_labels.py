# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for user-facing report terminology."""

from dokimi.report.generator import ReportGenerator


def test_report_generator_uses_context_arm_labels():
    eval_data = {
        "evaluations": [
            {
                "question_id": "q1",
                "question_text": "How to use parallel_for?",
                "category": "parallelism",
                "with_docs": {"aggregate": 80.0, "agreement_score": 0.9},
                "without_docs": {"aggregate": 60.0},
                "delta": 20.0,
            },
            {
                "question_id": "q2",
                "question_text": "How to avoid a scheduling mistake?",
                "category": "parallelism",
                "with_docs": {"aggregate": 40.0, "agreement_score": 0.9},
                "without_docs": {"aggregate": 70.0},
                "delta": -30.0,
            },
        ]
    }
    questions_data = {
        "questions": [
            {"id": "q1", "category": "parallelism", "source_type": "generated"},
            {"id": "q2", "category": "parallelism", "source_type": "generated"},
        ]
    }

    md = ReportGenerator().generate_report(
        eval_data,
        questions_data,
        multirun_with_averages=[60.0, 61.0, 60.5],
    )

    assert "Context Arm" in md
    assert "Baseline" in md
    assert "context hurt most" in md
    assert "Context-arm avg" in md
    assert ("WITH" + " | " + "WITHOUT") not in md
    assert ("WITH" + " Avg") not in md
    assert ("WITHOUT" + " Avg") not in md
    assert ("WITH" + "-docs") not in md


def _topic_rows(questions, evals=None):
    evals = evals or [
        {"question_id": q["id"], "question_text": q["id"], "delta": 20,
         "with_docs": {"aggregate": 80}, "without_docs": {"aggregate": 60}}
        for q in questions
    ]
    md = ReportGenerator().generate_report({"evaluations": evals}, {"questions": questions})
    return md.split("Performance by Topic/Persona")[1].split("\n---")[0]


def test_topic_persona_rows_follow_the_question_file():
    """#1308: topics and personas of the question file label the rows, not `unknown`."""
    rows = _topic_rows([
        {"id": "q1", "personas": ["new_adopter"], "topics": ["ranges"]},
        {"id": "q2", "personas": ["new_adopter"], "topics": ["cancellation"]},
    ])
    assert "| ranges / new_adopter | 1 |" in rows
    assert "| cancellation / new_adopter | 1 |" in rows
    assert "unknown" not in rows


def test_topic_persona_rows_fall_back():
    """#1308: one list alone, `persona_id`, then `unknown` (also empty lists, no entry)."""
    rows = _topic_rows([
        {"id": "q1", "topics": ["ranges"]},
        {"id": "q2", "personas": ["expert"]},
        {"id": "q3", "persona_id": "legacy", "topics": []},
        {"id": "q4", "personas": []},
    ], evals=[
        {"question_id": q, "question_text": q, "delta": 20,
         "with_docs": {"aggregate": 80}, "without_docs": {"aggregate": 60}}
        for q in ("q1", "q2", "q3", "q4", "q5")
    ])
    for label in ("| ranges | 1 |", "| expert | 1 |", "| legacy | 1 |", "| unknown | 2 |"):
        assert label in rows


def test_topic_persona_rows_keep_distinct_pairs_apart():
    """#1308: topic/persona pairs that print alike are still separate rows."""
    rows = _topic_rows([
        {"id": "q1", "topics": ["a / b"], "personas": ["c"]},
        {"id": "q2", "topics": ["a"], "personas": ["b / c"]},
    ])
    assert rows.count("| a / b / c | 1 |") == 2


def test_topic_only_and_persona_only_questions_stay_apart():
    """#1308: a topic `expert` and a persona `expert` are different groups."""
    questions = [{"id": "q1", "topics": ["expert"], "personas": []},
                 {"id": "q2", "topics": [], "personas": ["expert"]}]
    evals = [{"question_id": "q1", "question_text": "q1", "delta": 40,
              "with_docs": {"aggregate": 90}, "without_docs": {"aggregate": 50}},
             {"question_id": "q2", "question_text": "q2", "delta": -40,
              "with_docs": {"aggregate": 10}, "without_docs": {"aggregate": 50}}]
    assert _topic_rows(questions, evals).count("| expert | 1 |") == 2


def test_markdown_question_set_id_displays_hash_or_missing_marker():
    for value, expected in (("abc123", "`abc123`"), (None, "_(not recorded)_")):
        text = ReportGenerator().generate_report(
            {"run_metadata": {"question_set_hash": value}}, {"questions": []}
        )
        assert f"**Question Set ID:** {expected}" in text.splitlines()
