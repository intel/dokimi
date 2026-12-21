# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The API patterns of the persona analysis come from the fenced blocks CommonMark reads (#1672 box 3, #2050).

The analyzer's docstring: "The lines of the fenced code blocks of ``text`` that hold ``::`` or ``.``, stripped, the first
20. The blocks are CommonMark's (:func:`dokimi.markdown_blocks.read`), in block quotes and list items too."
"""

from __future__ import annotations

import pytest

from dokimi.personas.analyzer import PersonaAnalyzer

patterns = PersonaAnalyzer._extract_api_patterns_from_text


@pytest.mark.parametrize(("text", "want"), [
    ("````md\n```\nfoo::bar()\n```\n````\n~~~\nbaz.qux()\n~~~\n", ["foo::bar()", "baz.qux()"]),
    ("~~~cpp\nns::f();\n~~~\n", ["ns::f();"]),
    ("> ```\n> a.b()\n> ```\n", ["a.b()"]),
    ("- ```\n  a.b()\n  ```\n", ["a.b()"]),
    ("```\na.b()\n    ```\nc.d()\n", ["a.b()", "c.d()"]),
], ids=["longer-fence", "tilde-fence", "block-quote", "list-item", "closer-indented-four-columns"])
def test_the_patterns_are_the_lines_of_commonmark_fences(text, want):
    """#1672, #2050: a shorter run inside a longer fence, a tilde fence, a fence in a quote or a list item, and a
    closing run four columns in (which closes nothing) are read as CommonMark reads them."""
    assert patterns(text) == want


@pytest.mark.parametrize(("text", "want"), [
    ("```\ra.b()\r```\rc.d()\n", ["a.b()"]),
    ("```\na.b()\f```\nc.d()\n```\n", ["a.b()\f```", "c.d()"]),
], ids=["lone-carriage-return", "form-feed"])
def test_the_lines_are_those_markdown_it_counts(text, want):
    """#1672, #2050: a lone ``\\r`` ends a line, as markdown-it reads it, so a fence in a text with old Mac line ends
    opens and closes; a ``\\f`` ends none, so the backtick run after it does not close the block."""
    assert patterns(text) == want


def test_the_first_twenty_lines_in_document_order():
    """#1672, #2050: lines with neither ``::`` nor ``.`` are dropped and the list stops at 20, across blocks."""
    text = "```\nx\n" + "".join(f"a.f{i}()\n" for i in range(15)) + "```\n\n> ~~~\n" + "".join(
        f"> b::g{i}()\n" for i in range(10)) + "> ~~~\n"
    assert patterns(text) == [f"a.f{i}()" for i in range(15)] + [f"b::g{i}()" for i in range(5)]
