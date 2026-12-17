# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2039: the functions that escape a Markdown table cell, tried on every string of one to four characters over seven
(2,800 values) and read back by markdown-it-py's table rule. Two properties: the row keeps its two cells, and a code cell
gives its value back. A plain cell is not held to its text: a backslash or a backtick in a value is Markdown there.
The 16 functions at four characters take about 3 s on Linux.
A count that only goes down closes the file: the functions that escape a cell outside ``report/fmt.py``."""

from __future__ import annotations

import ast
import importlib
import itertools
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from dokimi.files import raise_unlistable

# (module, name, kind): ``plain`` is held to the row, ``code`` to the row and to its value too
FUNCTIONS = [
    ("report.fmt", "cell", "plain"), ("report.fmt", "code_cell", "code"),
    ("report.summary", "_cell", "plain"), ("report.summary", "_code", "code"),
    ("report.eval_report", "fmt_question", "plain"), ("report.exploration_report", "_cell", "plain"),
    ("dashboard.markdown_renderer", "_md_cell", "plain"), ("eval_coverage", "_cell", "plain"),
    ("skill_coverage", "_cell", "plain"), ("opportunities", "_cell", "plain"),
    ("external.catalog_receipts", "_text", "plain"), ("repos.conformance", "_table_text", "plain"),
    ("report.delivery", "cell", "plain"), ("report.arms_report", "_md_cell", "plain"),
    ("report.matrix_rollup_report", "_md_cell", "plain"), ("report.task_runs_report", "_md_cell", "plain"),
]
# a function that splits the row today: the test asserts it still does, so fixing it forces the row's removal
SPLITS_THE_ROW = {
    "report.eval_report.fmt_question": "#2037: a carriage return in the value ends the row",
    "report.exploration_report._cell": "#2037: a carriage return in the value ends the row",
    "opportunities._cell": "#2037: a carriage return in the value ends the row",
}
ALPHABET = ["a", "|", "\\", "`", " ", "\n", "\r"]
MAX_LENGTH = 4  # 2,800 values, about 3 s over the 16 functions; five characters are 19,607 values (70 s over 12 in the pilot)
VALUES = ["".join(chars) for length in range(1, MAX_LENGTH + 1) for chars in itertools.product(ALPHABET, repeat=length)]
_PARSER = MarkdownIt("commonmark").enable("table")
_SPACES = re.compile(r"\s+")
_SEPARATOR = re.compile(r"(?<!\\)\|")


def _normal(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def _visible(inline: Token) -> str:
    out = []
    for child in inline.children or []:
        if child.type in ("softbreak", "hardbreak"):
            out.append(" ")
        elif child.type == "html_inline":
            out.append(" " if child.content.lower() in ("<br>", "<br/>", "<br />") else child.content)
        else:
            out.append(child.content)
    return _normal("".join(out))


def read_row(written: str) -> tuple[bool, str]:
    """Whether the table has one body row of two cells, the second ``end``, nothing after it; and the first cell's text.
    The parser cuts a row to the header's width, so a written cell with an unescaped ``|`` is refused before it is parsed."""
    if _SEPARATOR.search(written):
        return False, ""
    tokens = _PARSER.parse(f"| h1 | h2 |\n|---|---|\n| {written} | end |\n")
    kinds = [token.type for token in tokens]
    body: list[Token] = []
    inside = False
    for token in tokens:
        if token.type == "tbody_open":
            inside = True
        elif token.type == "tbody_close":
            inside = False
        elif inside and token.type == "inline":
            body.append(token)
    after = tokens[kinds.index("table_close") + 1:] if "table_close" in kinds else tokens
    if [_visible(cell) for cell in body[1:]] != ["end"] or after:
        return False, ""
    return True, _visible(body[0])


def _function(module: str, name: str) -> Callable[[str], str]:
    found = getattr(importlib.import_module(f"dokimi.{module}"), name)
    assert callable(found), f"dokimi.{module}.{name} is no function"
    return cast("Callable[[str], str]", found)


def _splitting(module: str, name: str) -> list[str]:
    function = _function(module, name)
    return [value for value in VALUES if not read_row(function(value))[0]]


def _label(case: tuple[str, str, str]) -> str:
    return f"{case[0]}.{case[1]}"


def _shown(values: list[str]) -> str:
    return f"{len(values)} of {len(VALUES)} values, the first: " + ", ".join(repr(v) for v in values[:8])


@pytest.mark.parametrize("case", [c for c in FUNCTIONS if _label(c) not in SPLITS_THE_ROW], ids=_label)
def test_the_row_keeps_its_two_cells(case: tuple[str, str, str]):
    splitting = _splitting(case[0], case[1])
    assert not splitting, _shown(splitting)


@pytest.mark.parametrize("case", [c for c in FUNCTIONS if _label(c) in SPLITS_THE_ROW], ids=_label)
def test_a_function_on_the_baseline_still_splits_the_row(case: tuple[str, str, str]):
    reason = SPLITS_THE_ROW[_label(case)]
    splitting = _splitting(case[0], case[1])
    assert splitting, f"{_label(case)} no longer splits the row: remove its row from SPLITS_THE_ROW ({reason})"
    without_return = [value for value in splitting if "\r" not in value]
    assert not without_return, f"{_label(case)} splits the row on a value with no carriage return, not only the known defect: {_shown(without_return)}"


@pytest.mark.parametrize("case", [c for c in FUNCTIONS if c[2] == "code"], ids=_label)
def test_a_code_cell_gives_its_value_back(case: tuple[str, str, str]):
    function = _function(case[0], case[1])
    changed = []
    for value in VALUES:
        ok, text = read_row(function(value))
        if ok and text != _normal(value):
            changed.append(value)
    assert not changed, _shown(changed)


def test_a_formatter_that_adds_a_cell_is_caught_by_both_properties():
    function = _function("report.fmt", "code_cell")
    assert not [v for v in VALUES[:50] if read_row(function(v) + " | end")[0]]


def test_the_baseline_and_the_list_name_functions_of_the_list():
    labels = [_label(c) for c in FUNCTIONS]
    assert len(set(labels)) == len(labels) and set(SPLITS_THE_ROW) <= set(labels)


def test_the_reader_tells_a_split_row_and_a_changed_text_from_a_whole_one():
    assert read_row("a") == (True, "a")
    assert read_row("`a|b`") == (False, "")
    assert read_row("a | b")[0] is False
    assert read_row("a | end | extra") == (False, "")  # the parser would cut the row to two cells and read ``a``
    assert read_row("a\\| end") == (True, "a| end")
    assert read_row("a\rb | b")[0] is False
    assert read_row("a | end |\n\n| x")[0] is False  # one row of two cells, then a paragraph
    assert read_row("x<br>y") == (True, "x y")
    assert read_row("a\\|b") == (True, "a|b")


PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
SHARED_HELPER = "report/fmt.py"
# the escapes outside the shared helper today: ``file:function`` (a function of one parameter that escapes ``|`` and
# returns it) and ``file:function (inline)`` (an escape inside a longer function that builds a row). #2037 moves them
ESCAPES_OUTSIDE_THE_HELPER = {
    "dashboard/markdown_renderer.py:_md_cell",
    "eval_coverage.py:_cell",
    "external/catalog_receipts.py:_text",
    "opportunities.py:_cell",
    "report/eval_report.py:fmt_question",
    "report/exploration_report.py:_cell",
    "report/summary.py:_cell",
    "report/summary.py:_code",
    "repos/conformance.py:_table_text",
    "skill_coverage.py:_cell",
    "commands/context.py:_table (inline)",
    "scorecard/build.py:markdown (inline)",
}


def _is_pipe_escape(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "replace"
            and bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "|")


def pipe_escapes(source: str, filename: str) -> set[str]:
    """The sites in ``source`` that escape ``|`` for a table cell with ``.replace("|", ...)``: a function of one
    parameter is ``file:function``, a longer function that builds a row around the escape is ``file:function (inline)``."""
    found: set[str] = set()

    def visit(node: ast.AST, owner: ast.FunctionDef | ast.AsyncFunctionDef | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node
        if _is_pipe_escape(node) and owner is not None:
            arguments = owner.args
            single = len(arguments.args) + len(arguments.kwonlyargs) + len(arguments.posonlyargs) == 1 and not arguments.vararg
            found.add(f"{filename}:{owner.name}" + ("" if single else " (inline)"))
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(ast.parse(source), None)
    return found


def _package_escapes() -> set[str]:
    found: set[str] = set()
    for directory, names, files in os.walk(PACKAGE, onerror=raise_unlistable):
        names.sort()
        for name in sorted(files):
            path = Path(directory) / name
            relative = path.relative_to(PACKAGE).as_posix()
            if name.endswith(".py") and relative != SHARED_HELPER:
                found |= pipe_escapes(path.read_text(encoding="utf-8"), relative)
    return found


def test_the_escapes_outside_the_shared_helper_only_go_down():
    found = _package_escapes()
    new = sorted(found - ESCAPES_OUTSIDE_THE_HELPER)
    gone = sorted(ESCAPES_OUTSIDE_THE_HELPER - found)
    assert not new, f"a new escape of a table cell outside {SHARED_HELPER}, use its helper: {new}"
    assert not gone, f"an escape is gone: lower ESCAPES_OUTSIDE_THE_HELPER by {gone}"


def test_the_rule_finds_a_function_and_an_inline_escape_in_a_source_text():
    source = (
        "def cell(text):\n"
        "    return text.replace('|', '\\\\|')\n"
        "def other(text):\n"
        "    return text.strip()\n"
        "def table(rows, width):\n"
        "    return ['| ' + r.replace('|', '\\\\|') + ' |' for r in rows]\n"
    )
    assert pipe_escapes(source, "x.py") == {"x.py:cell", "x.py:table (inline)"}
    assert pipe_escapes("def f(a):\n    return a.replace('x', 'y')\n", "y.py") == set()


def test_ten_of_the_listed_functions_are_escapes_outside_the_helper():
    listed = [f"{module.replace('.', '/')}.py:{name}" for module, name, _ in FUNCTIONS]
    assert sorted(s for s in listed if s in ESCAPES_OUTSIDE_THE_HELPER) == sorted(
        s for s in ESCAPES_OUTSIDE_THE_HELPER if "(inline)" not in s)
