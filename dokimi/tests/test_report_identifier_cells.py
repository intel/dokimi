# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An identifier cell (arm, harness, run, model, product or task name) with a pipe keeps its table row whole."""

from __future__ import annotations

import re

import pytest
from markdown_it import MarkdownIt

from dokimi.records import records
from dokimi.report import single_condition_report
from dokimi.report.arms_report import render_arms_report
from dokimi.report.delivery import render as render_delivery
from dokimi.report.model_compare import generate_section_report
from dokimi.report.plugin_delta_report import render_plugin_delta_report
from dokimi.report.subject_report import render_subject_scorecard
from dokimi.report.task_runs_report import render_task_runs_report

_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
_SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")
_SIG = {"n": 6, "delta_mean": 5.0, "cohens_d": 0.8, "effect": "large", "ci_lo": 1.0, "ci_hi": 9.0,
        "p": 0.03, "p_adjusted": 0.03, "significant_adjusted": True, "correction": "holm", "family_size": 1}


def _tables(md: str) -> list[list[str]]:
    lines = md.splitlines()
    tables: list[list[str]] = []
    for i in range(len(lines) - 1):
        if lines[i].startswith("|") and _SEPARATOR.match(lines[i + 1]):
            table = [lines[i], lines[i + 1]]
            for body in lines[i + 2:]:
                if not body.startswith("|"):
                    break
                table.append(body)
            tables.append(table)
    return tables


def _assert_rows_whole(md: str) -> None:
    tables = _tables(md)
    assert tables, "the report has tables"
    for table in tables:
        width = len(_UNESCAPED_PIPE.findall(table[0]))
        for row in table[1:]:
            assert len(_UNESCAPED_PIPE.findall(row)) == width, row


def test_arms_report_arm_names():
    data = {
        "library_name": "lib", "model": "m", "provider": "p",
        "arms": ["baseline", "do|cs"], "baseline_arm": "baseline", "total_questions": 1, "answers": [],
        "evaluations": [{"question_id": "q1", "question_text": "plain",
                         "scores": {"baseline": {"aggregate": 70}, "do|cs": {"aggregate": 75}}}],
        "summary": {"per_arm": {"baseline": {"avg_aggregate": 70.0, "n": 1},
                                "do|cs": {"avg_aggregate": 75.0, "n": 1, "significance": _SIG}}},
    }
    md = render_arms_report(data)
    _assert_rows_whole(md)
    assert r"`do\|cs`" in md


@pytest.mark.parametrize("arm", [r"do\|cs", r"do\\|cs"])
def test_arms_report_preserves_backslashes_in_code_cells(arm):
    data = {
        "library_name": "lib", "model": "m", "provider": "p",
        "arms": [arm], "baseline_arm": arm, "total_questions": 0, "answers": [], "evaluations": [],
        "summary": {"per_arm": {arm: {"avg_aggregate": 75.0, "n": 1}}},
    }
    md = render_arms_report(data)
    html = MarkdownIt("commonmark").enable("table").render(md)
    assert f'<td><code>{arm}</code></td>\n<td style="text-align:right">75.0</td>' in html


def test_plugin_delta_arm_names():
    out = {
        "library_name": "lib", "provider": "p", "model": "m", "harness": "h", "plugin_set": "x",
        "total_questions": 1, "arms": ["sk|ill"],
        "score_deltas": {"sk|ill": {"n": 1, "baseline_avg_aggregate": 80.0,
                                    "plugin_avg_aggregate": 85.0, "aggregate_delta": 5.0}},
        "cost_deltas": {"sk|ill": {}},
        "answer_text_deltas": {"sk|ill": {}},
    }
    md = render_plugin_delta_report(out)
    _assert_rows_whole(md)
    assert r"`sk\|ill`" in md


def test_task_runs_harness_and_task_names():
    harness, task = "do|cs", "t|1"
    data = {
        "schema_version": "task_runs.v1", "model": "haiku", "repeats": 1,
        "baseline_harness": harness, "harnesses": [harness],
        "tasks": [{"name": task, "path": "p", "metadata": {"difficulty": "easy"},
                   "verifier": {}, "agent": {}, "environment": {}}],
        "results": [{"task": task, "harness": harness, "passed": True, "reward": 1.0, "returncode": 0,
                     "output_dir": None, "metrics": {"operation_count": 1, "operations_by_type": {},
                                                     "cost_usd": 0.1}}],
        "summary": {"per_harness": {harness: {
            "n": 1, "passed": 1, "pass_rate": 1.0, "avg_reward": 1.0, "elapsed_sec": 60.0,
            "operation_count": 1, "operations_by_type": {},
            "cost": {"total_cost_usd": 0.1, "cost_known_n": 1, "completion_tokens": 10, "cache_read_tokens": 0}}},
            "comparisons": {}},
    }
    md = render_task_runs_report(data)
    _assert_rows_whole(md)
    assert r"`do\|cs`" in md
    assert r"| t\|1 |" in md


def test_model_compare_run_model_and_arm_names():
    run = {
        "baseline_arm": "baseline", "model": "m|x", "provider": "p",
        "judge_model": "j|m", "judge_provider": "p",
        "evaluations": [
            {"question_id": f"q{i}", "question_text": f"question {i}", "difficulty": "easy",
             "scores": {"baseline": {"aggregate": 50 + i}, "w|ctx": {"aggregate": 60 + i}}}
            for i in range(3)
        ],
        "cost_summary": {"baseline": {"total_cost_usd": 0.1, "cost_known_n": 3, "total_llm_calls": 3,
                                      "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                                      "mean_latency_sec": 1.0, "cache_hit_ratio": 0.0, "n": 3}},
    }
    md = "\n".join(generate_section_report([("r|1", run)], ["r|1"], "Regular", treatment_arm="w|ctx"))
    _assert_rows_whole(md)
    assert r"**r\|1**" in md
    assert r"m\|x" in md
    assert r"`w\|ctx`" in md


def test_single_condition_condition_and_question_ids():
    cond = "k|nowledge"
    evals = records(
        [{"question_id": "q|1", "question_text": "Q1?", "difficulty": "easy",
          "arms": {cond: {"answer": "a"}}, "scores": {cond: {"aggregate": 80.0}}}],
        source="eval.json", kind="evaluations",
    )
    md = single_condition_report.render(evals, {}, "lib", "now", cond)
    _assert_rows_whole("\n".join(md))
    assert r"| q\|1 |" in "\n".join(md)


def test_subject_scorecard_product_cell_and_harness_names():
    scorecard = {
        "subject": {"id": "s", "kind": "skill", "ref": "r"},
        "cells": [{"product": "pr|od", "matrix_cell": "c|1", "harness": "h|1", "plugin_set": "p|s",
                   "artifact": "a|b"}],
        "work": {"summary": {"per_harness": {"h|1": {"pass_rate": 1.0, "passed": 1, "scored": 1,
                                                     "errored": 0}}}},
        "novelty": {"cells": [{"artifact": {"ref": "a\\|b"}, "model": "m|1"}]},
    }
    md = render_subject_scorecard(scorecard)
    _assert_rows_whole(md)
    assert r"| pr\|od |" in md
    assert r"`h\|1`" in md
    html = MarkdownIt("commonmark").enable("table").render(md)
    assert "<td><code>a\\|b</code></td>\n<td><code>m|1</code></td>" in html


def test_delivery_arm_names():
    data = {
        "mode": "scan", "date": "2026-12-02",
        "identity": {"profile": "p", "artifact": "a", "model": "m"},
        "summary": {},
        "observations": [{"task": "t", "arm": "a|b", "repeat": 1, "outcome": "ok"}],
        "reproduce": "true",
    }
    md = render_delivery(data)
    _assert_rows_whole(md)
    assert r"| a\|b |" in md


def test_delivery_arm_name_keeps_its_other_characters_as_they_were():
    data = {
        "mode": "scan", "date": "2026-12-02",
        "identity": {"profile": "p", "artifact": "a", "model": "m"},
        "summary": {},
        "observations": [{"task": "t", "arm": "a&b<c", "repeat": 1, "outcome": "ok"}],
        "reproduce": "true",
    }
    assert "| a&b<c | 1 | ok |" in render_delivery(data)


def test_arms_report_agentic_and_selection_arm_names():
    data = {
        "library_name": "lib", "model": "m", "provider": "p",
        "arms": ["do|cs"], "baseline_arm": "do|cs", "total_questions": 0, "answers": [], "evaluations": [],
        "agentic_usage_summary": {"do|cs": {"n": 1, "tool_use_rate": 1.0, "avg_tool_calls": 2.0,
                                            "skill_load_rate": None, "avg_iterations": 1.0,
                                            "tool_counts": "stamped"}},
        "skill_selection_summary": {"do|cs": {"selection_accuracy": 1.0, "recall": 1.0, "precision": 1.0,
                                              "recall_any": 1.0, "multi_load_rate": 0.0,
                                              "misroute_rate": 0.0, "false_trigger_rate": 0.0,
                                              "n_positive": 1, "n_negative": 0, "n": 1, "n_failed": 0}},
    }
    md = render_arms_report(data)
    _assert_rows_whole(md)
    assert md.count(r"`do\|cs`") == 2
