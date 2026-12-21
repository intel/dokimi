# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A table cell holding a pipe or a line break stays one cell: the row keeps its column count."""

from __future__ import annotations

import re

import pytest
from markdown_it import MarkdownIt

from dokimi.report.fmt import cell
from dokimi.report.generator import ReportGenerator

_UNESCAPED_PIPE = re.compile(r"(?<!\\)(?:\\\\)*\|")


def _tables(md: str) -> list[list[str]]:
    """Each Markdown table as its lines: a header row, its separator row, then the body rows."""
    tables: list[list[str]] = []
    lines = md.splitlines()
    for i, line in enumerate(lines[:-1]):
        if line.startswith("|") and lines[i + 1].startswith("|---"):
            table = [line, lines[i + 1]]
            for body in lines[i + 2:]:
                if not body.startswith("|"):
                    break
                table.append(body)
            tables.append(table)
    return tables


def _report(question_text: str, topic: str) -> str:
    evals = [
        {"question_id": f"q{n}", "question_text": question_text if n == 1 else f"plain {n}", "delta": 20 - n,
         "with_docs": {"aggregate": 80 - n}, "without_docs": {"aggregate": 60}}
        for n in (1, 2)
    ]
    questions = [
        {"id": "q1", "topics": [topic], "personas": ["expert"]},
        {"id": "q2", "topics": ["plain"], "personas": ["expert"]},
    ]
    return ReportGenerator().generate_report({"evaluations": evals}, {"questions": questions})


def test_question_text_and_topic_with_pipe_and_newline_keep_every_row_whole():
    md = _report("How is a|b split\nacross lines?", "ranges|x")

    tables = _tables(md)
    assert tables, "the report has tables"
    for table in tables:
        width = len(_UNESCAPED_PIPE.findall(table[0]))
        for row in table[1:]:
            assert len(_UNESCAPED_PIPE.findall(row)) == width, row

    assert r"How is a\|b split across lines?" in md
    assert r"ranges\|x" in md


@pytest.mark.parametrize("topic", [r"a\|b", r"a\\|b"])
def test_backslashes_before_a_pipe_keep_the_topic_and_scores_in_their_cells(topic: str):
    md = _report("question with a topic", topic)
    html = MarkdownIt("commonmark").enable("table").render(md)

    assert (
        f"<td>{topic} / expert</td>\n"
        "<td>1</td>\n"
        "<td>79.0</td>\n"
        "<td>60.0</td>\n"
        "<td><strong>+19.0</strong></td>"
    ) in html
    row = next(line for line in md.splitlines() if "/ expert | 1 | 79.0" in line)
    assert len(_UNESCAPED_PIPE.findall(row)) == 6, row


@pytest.mark.parametrize(("source", "rendered"), [
    (r"`a\|b` with a\|b", r"<code>a\|b</code> with a\|b"),
    (r"x|y `a\|b` c|d", r"x|y <code>a\|b</code> c|d"),
    (r"`a\|b` `", r"<code>a\|b</code> `"),
    (r"``a` \|b``", r"<code>a` \|b</code>"),
    (r"\`a\|b`", r"`a\|b`"),
])
def test_backslash_escaping_preserves_inline_code(source: str, rendered: str):
    md = _report("question with a topic", source)
    html = MarkdownIt("commonmark").enable("table").render(md)

    assert (
        "<tr>\n"
        f"<td>{rendered} / expert</td>\n"
        "<td>1</td>\n"
        "<td>79.0</td>\n"
        "<td>60.0</td>\n"
        "<td><strong>+19.0</strong></td>\n"
        "</tr>"
    ) in html


def test_question_id_with_pipe_is_escaped():
    evals = [
        {"question_id": qid, "question_text": f"plain {qid}", "delta": 20 - n,
         "with_docs": {"aggregate": 80 - n}, "without_docs": {"aggregate": 60}}
        for n, qid in enumerate(["q|1", "q2"])
    ]
    questions = [{"id": "q|1"}, {"id": "q2"}]
    md = ReportGenerator().generate_report({"evaluations": evals}, {"questions": questions})

    assert r"| q\|1 |" in md
    for table in _tables(md):
        width = len(_UNESCAPED_PIPE.findall(table[0]))
        assert all(len(_UNESCAPED_PIPE.findall(row)) == width for row in table[1:])


def test_failure_rows_escape_the_label_and_evidence():
    """The Failure Analysis rows (description, diagnosis label, evidence) keep a pipe inside its cell."""
    from dokimi.report.generator import _md_failures

    failure_summary = {
        "counts": {},
        "total": 1,
        "failures": [{
            "question_id": "q|1",
            "delta": -2,
            "diagnosis": {"label": "a|b", "evidence": {"note": "x|y"}},
        }],
    }
    rows = [line for line in _md_failures(failure_summary) if line.startswith("| q")]
    assert rows == [r"| q\|1 | **-2.0** | a\|b | note=x\|y |"], rows


def test_diagnosis_summary_escapes_description(monkeypatch: pytest.MonkeyPatch):
    from dokimi.eval.diagnoser import EMPTY_RETRIEVAL
    from dokimi.report import generator

    monkeypatch.setitem(generator.DIAGNOSIS_DESCRIPTIONS, EMPTY_RETRIEVAL, "First|second\nNext")
    lines = generator._md_failures({"counts": {EMPTY_RETRIEVAL: 1}, "total": 2})

    assert r"| 🔴 Empty retrieval | 1 | 50% | First\|second Next |" in lines


def test_cell_keeps_a_stray_backtick_after_a_code_span():
    assert cell(r"`a\|b` `") == r"`a\\|b` `"


def _unescaped_pipes(text: str) -> int:
    """The pipes that split a row: the table splitter reads a pipe with any backslash right before it as escaped."""
    return len(re.findall(r"(?<!\\)\|", text))


def test_cell_keeps_a_backslash_before_a_pipe_and_the_pipe_escaped():
    """A backslash right before a pipe is doubled, so the pipe stays escaped and the backslash prints."""
    from dokimi.report import fmt

    value = fmt.cell("a\\|b")
    assert value == "a\\\\\\|b"
    assert _unescaped_pipes(f"| {value} | z |") == 3  # two cells: the leading, middle and trailing pipes only


def test_carriage_return_is_a_space_in_every_table_cell_helper():
    from dokimi.report import fmt
    from dokimi.report.arms_report import _md_cell as arms_md_cell
    from dokimi.report.matrix_rollup_report import _md_cell as rollup_md_cell
    from dokimi.report.task_runs_report import _md_cell as task_md_cell

    for helper in (fmt.cell, arms_md_cell, task_md_cell, rollup_md_cell):
        assert helper("a\rb") == "a b", helper.__module__


def test_code_cell_keeps_a_backtick_inside_and_escapes_a_pipe():
    from dokimi.report import fmt

    assert fmt.code_cell("arm") == "`arm`"
    assert fmt.code_cell("a`b") == "``a`b``"
    assert fmt.code_cell("`x`") == "`` `x` ``"
    assert fmt.code_cell("a|b") == "`a\\|b`"
    assert fmt.code_cell("a``b") == "```a``b```"
    assert _unescaped_pipes(f"| {fmt.code_cell(chr(97) + chr(92) + '|' + 'b')} | z |") == 3


def test_every_table_cell_helper_keeps_a_backslash_before_a_pipe():
    """Each report table prints a backslash written right before a pipe and keeps the pipe inside its cell."""
    from dokimi.report.arms_report import _md_cell as arms_md_cell
    from dokimi.report.matrix_rollup_report import _md_cell as rollup_md_cell
    from dokimi.report.task_runs_report import _md_cell as task_md_cell

    md = MarkdownIt("commonmark").enable("table")
    for helper in (arms_md_cell, task_md_cell, rollup_md_cell):
        html = md.render(f"| h | z |\n|---|---|\n| {helper('a' + chr(92) + '|b')} | z |\n")
        assert "<td>a" + chr(92) + "|b</td>" in html, helper.__module__


def test_code_cell_of_an_empty_value_is_an_empty_cell():
    """Two backticks in a row display as two literal backticks, so the empty value is the empty cell (#2080)."""
    from dokimi.report import fmt

    assert fmt.code_cell("") == ""
    html = MarkdownIt("commonmark").enable("table").render(f"| h | z |\n|---|---|\n| {fmt.code_cell('')} | end |\n")
    assert "<td></td>\n<td>end</td>" in html


@pytest.mark.parametrize(("value", "span"), [(" ", " "), ("\t", "\t"), ("\n", " "), ("\r\n", " ")])
def test_code_cell_of_white_space_keeps_a_code_span(value: str, span: str):
    """A value of white space only stays a code span that reads back as one space or tab."""
    from dokimi.report import fmt

    html = MarkdownIt("commonmark").enable("table").render(f"| h |\n|---|\n| {fmt.code_cell(value)} |\n")
    assert f"<td><code>{span}</code></td>" in html


@pytest.mark.parametrize("value", ["a`", "`a"])
def test_code_cell_keeps_a_value_with_one_edge_backtick_in_its_span(value: str):
    """A value that starts or ends with a backtick renders as exactly that value in one code span."""
    from dokimi.report import fmt

    html = MarkdownIt("commonmark").enable("table").render(f"| h |\n|---|\n| {fmt.code_cell(value)} |\n")
    assert f"<td><code>{value}</code></td>" in html
