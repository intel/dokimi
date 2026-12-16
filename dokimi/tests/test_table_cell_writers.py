# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2037: every writer of a Markdown table cell keeps one rule for a pipe, a backslash before a pipe, a backtick and a line break.

The kind of input is a value written into a table cell. A carriage return (alone or in ``\\r\\n``) ends a line in
CommonMark, so a cell that kept one split its row. The round trip of every helper over generated values is #2039.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

import pytest
from markdown_it import MarkdownIt

from dokimi import eval_coverage, opportunities, skill_coverage
from dokimi.cli import build_parser
from dokimi.dashboard import markdown_renderer
from dokimi.markdown_cell import cell
from dokimi.external import catalog_receipts
from dokimi.report import exploration_report, summary
from dokimi.report.eval_report import fmt_question
from dokimi.repos import conformance
from dokimi.scorecard.build import markdown as scorecard_markdown

ARTIFACTS = Path(__file__).resolve().parent / "fixtures" / "artifacts"

#: Each member of the kind: a pipe, a backslash before a pipe, a backtick (inside and at the edge), the three line
#: breaks, a leading and a trailing space, an empty string, and a tag.
SHAPES = {
    "pipe": "a|b",
    "backslash-pipe": "a\\|b",
    "backtick": "a`b",
    "edge-backtick": "`a",
    "trailing-backtick": "a`",
    "lf": "a\nb",
    "cr": "a\rb",
    "crlf": "a\r\nb",
    "edge-spaces": " a ",
    "empty": "",
    "tag": "<b>x</b>",
}

#: The cell of ``fmt.cell``: a pipe is escaped, a backslash before it is doubled, a line break is a space.
CELL = {
    "pipe": "a\\|b",
    "backslash-pipe": "a\\\\\\|b",
    "backtick": "a`b",
    "edge-backtick": "`a",
    "trailing-backtick": "a`",
    "lf": "a b",
    "cr": "a b",
    "crlf": "a b",
    "edge-spaces": " a ",
    "empty": "",
    "tag": "<b>x</b>",
}
STRIPPED = {**CELL, "edge-spaces": "a"}
ENTITIES = {**CELL, "tag": "&lt;b&gt;x&lt;/b&gt;"}
BREAKS = {**CELL, "lf": "a<br>b", "cr": "a<br>b", "crlf": "a<br>b"}
#: ``fmt.code_cell``: the value in one code span; the pipe's backslash stays literal inside it.
CODE = {
    "pipe": "`a\\|b`",
    "backslash-pipe": "`a\\\\|b`",
    "backtick": "``a`b``",
    "edge-backtick": "`` `a ``",
    "trailing-backtick": "`` a` ``",
    "lf": "`a b`",
    "cr": "`a b`",
    "crlf": "`a b`",
    "edge-spaces": "` a `",
    "tag": "`<b>x</b>`",
}

WRITERS: dict[str, tuple[Callable[[Any], str], dict[str, str]]] = {
    "report/eval_report.fmt_question": (fmt_question, STRIPPED),
    "opportunities._cell": (opportunities._cell, CELL),
    "report/exploration_report._cell": (exploration_report._cell, BREAKS),
    "report/summary._cell": (summary._cell, ENTITIES),
    "report/summary._code": (summary._code, CODE),
    "dashboard/markdown_renderer._md_cell": (markdown_renderer._md_cell, STRIPPED),
    "eval_coverage._cell": (eval_coverage._cell, CELL),
    "skill_coverage._cell": (skill_coverage._cell, CELL),
    "external/catalog_receipts._text": (catalog_receipts._text, ENTITIES),
    "repos/conformance._table_text": (conformance._table_text, STRIPPED),
}
CASES = [(writer, shape) for writer, (_, expected) in WRITERS.items() for shape in SHAPES if shape in expected]


@pytest.mark.parametrize(("writer", "shape"), CASES, ids=[f"{w}-{s}" for w, s in CASES])
def test_each_writer_writes_the_cell_of_every_shape(writer: str, shape: str):
    function, expected = WRITERS[writer]
    assert function(SHAPES[shape]) == expected[shape]


@pytest.mark.parametrize(("writer", "expected"), [
    ("report/eval_report.fmt_question", ""),
    ("report/exploration_report._cell", ""),
    ("report/summary._cell", "—"),
    ("external/catalog_receipts._text", "None"),
])
def test_a_none_value_keeps_the_mark_its_writer_has_for_it(writer: str, expected: str):
    assert WRITERS[writer][0](None) == expected


@pytest.mark.parametrize(("value", "expected"), [
    ("`a\\|b`", "`a\\\\|b`"),
    ("x|y `a\\|b` c|d", "x\\|y `a\\\\|b` c\\|d"),
    ("`a\\|b` `", "`a\\\\|b` `"),
    ("``a` \\|b``", "``a` \\\\|b``"),
    ("\\`a\\|b`", "\\`a\\\\\\|b`"),
    ("a\\|b `c|d`", "a\\\\\\|b `c\\|d`"),
])
def test_a_backslash_before_a_pipe_inside_a_code_span_stays_literal(value: str, expected: str):
    assert cell(value) == expected


def _table_html(markdown: str) -> str:
    return MarkdownIt("commonmark").enable("table").render(markdown)


def test_report_eval_keeps_a_question_with_a_windows_line_ending_in_one_row(tmp_path: Path):
    """Read back with the table rule of markdown-it-py, the row of ``q1`` in every table that prints the question holds the whole text."""
    data = json.loads((ARTIFACTS / "eval.v1.json").read_text(encoding="utf-8"))
    question = "How do I build it?\r\nOn Windows, with two lines."
    data["evaluations"][0]["question_text"] = question
    evaluation, out = tmp_path / "eval.json", tmp_path / "report.md"
    evaluation.write_text(json.dumps(data), encoding="utf-8")
    args = build_parser().parse_args(["report", "eval", "--product", "P", "--eval", str(evaluation), "--out", str(out)])
    args.func(args)

    report = out.read_text(encoding="utf-8")
    html = _table_html(report)
    assert html.count("<td>How do I build it? On Windows, with two lines.</td>") == 4  # the four tables that print it
    assert "<td>On Windows" not in html
    assert "\r" not in report


@pytest.mark.parametrize("shape", [shape for shape in SHAPES if shape not in ("empty", "edge-spaces", "tag")])
def test_a_trace_path_with_a_special_character_stays_in_one_cell_of_the_trace_table(shape: str):
    from dokimi.commands.context import _table

    keys = ("calls", "first_prompt_tokens", "peak_prompt_tokens", "growth_tokens", "compactions", "tool_calls",
            "failed_tool_calls", "repeated_tool_calls", "tool_result_chars")
    table = _table([{"trace": f"x/{SHAPES[shape]}", **dict.fromkeys(keys, 0)}], None)

    assert table.splitlines()[2:] == [f"| x/{CELL[shape]} | " + " | ".join(["0"] * 9) + " |"]
    assert len(re.findall(r"<tr>", _table_html(table))) == 2


def _card(measurement: str) -> dict[str, Any]:
    action = {"action": "A1", "name": "Install", "measurement": measurement, "status": "pass", "record": None}
    return {"product": "P", "badge": "Ready", "profile": "profile", "actions": [action], "fixes": [], "notes": []}


@pytest.mark.parametrize("shape", [shape for shape in SHAPES if shape not in ("empty", "tag")])
def test_a_scorecard_measurement_is_one_cell_of_its_row(shape: str):
    table = scorecard_markdown(_card(SHAPES[shape]))

    assert f"| A1. Install | {CELL[shape]} | pass | — |" in table.splitlines()
    assert len(re.findall(r"<tr>", _table_html(table))) == 2
