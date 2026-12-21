# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The fenced blocks `catalog check` reads installs from are CommonMark's (#1672 box 1, #2048).

docs/external-content.md: "Installs are read from code only: the fenced blocks and code spans of a prose file"; "A
fenced block is read as CommonMark reads it: in a block quote or a list item too, without the `>` or the item's
indentation, and closed only by a fence of the same character, at most three columns in and at least as long".
"""

from __future__ import annotations

import pytest

from dokimi.external import command_checks
from dokimi.external.command_checks import skill_md_findings


def _installs(text: str) -> list[str]:
    return [message for code, message in skill_md_findings(text) if code == "install-unpinned"]


@pytest.mark.parametrize(("text", "code"), [
    ("```sh\npip install foo\n    ```\nnot code pip install bar\n", ["pip install foo", "    ```", "not code pip install bar"]),
    ("> ~~~sh\n> pip install foo\n> ~~~\n", ["pip install foo"]),
    ("- ```sh\n  pip install foo\n\n  pip install bar\n  ```\n", ["pip install foo", "", "pip install bar"]),
    ("````md\n```\npip install foo\n````\n", ["```", "pip install foo"]),
    ("~~~ `sh`\npip install foo\n~~~\n", ["pip install foo"]),
    ("> ```\n> pip install foo\n> ```\n\n- ~~~\n  pip install bar\n  ~~~\n",
     ["pip install foo", command_checks.BLOCK_END, "pip install bar"]),
], ids=["closer-indented-four-columns", "block-quote", "list-item", "longer-fence", "tilde-fence", "two-blocks"])
def test_the_code_of_a_fenced_block_is_its_commonmark_content(text, code):
    """#1672, #2048: each block gives its content lines then a block end; a quote's `>` and an item's indent are cut,
    and a closing run four columns in closes nothing, so the block runs to the end."""
    assert command_checks._code_text(text, True).split("\n")[:len(code) + 1] == [*code, command_checks.BLOCK_END]


@pytest.mark.parametrize(("text", "found"), [
    ("# Tool\n\n```sh\npip install foo\n    ```\nnot code pip install bar\n", "2 installs name no version (pip foo, pip bar)"),
    ("# Tool\n\n> ~~~sh\n> pip install foo\n> ~~~\n", "1 install name no version (pip foo)"),
    ("# Tool\n\n- ```sh\n  pip install foo\n\n  pip install bar\n  ```\n", "2 installs name no version (pip foo, pip bar)"),
], ids=["closer-indented-four-columns", "block-quote", "list-item"])
def test_catalog_check_finds_the_installs_of_a_commonmark_fence(text, found):
    """#1672, #2048: the install-unpinned finding counts the installs in a fence that the old line loop did not
    read as one (a quoted tilde fence, a list item's fence with a blank line) or closed too early."""
    assert [message[:len(found)] for message in _installs(text)] == [found]


@pytest.mark.parametrize("end", ["\f", "\u2028"])
def test_a_form_feed_or_line_separator_in_a_fence_ends_no_line(end):
    """#1672, #2048: the lines are those markdown-it counts (``markdown_blocks.lines``): a ``\\f`` or ``\\u2028``
    before a backtick run inside a block does not close it, so the install after it is still code."""
    found = "2 installs name no version (pip foo, npm bar)"
    text = f"# Tool\n\n```sh\npip install foo{end}```\nnpm install bar\n```\n"
    assert [message[:len(found)] for message in _installs(text)] == [found]
