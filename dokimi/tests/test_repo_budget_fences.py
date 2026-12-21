# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""`repo budget` and `repo reach` follow no @import inside a fenced block, read as CommonMark reads it (#1672 box 2,
#2049).

docs/repo-evaluation-contract.md: an import is followed "not in a code span or a fenced block (as CommonMark reads it,
in a block quote or a list item too; an indented code block is still read)".
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from dokimi.repos.budget import budget
from dokimi.repos.reach_held import ImportGraph
from dokimi.repos.source import WorkTree

NAMES = ("CLAUDE.md", "AGENTS.md")
TARGETS = ("a.md", "b.md", "c.md")


def _tree(root, claude: str) -> WorkTree:
    root.mkdir()
    (root / "CLAUDE.md").write_text(claude, encoding="utf-8")
    for name in TARGETS:
        (root / name).write_text(name, encoding="utf-8")
    return WorkTree(root)


def _budget_imports(tree: WorkTree) -> set[str]:
    return {e["path"] for e in budget(tree, NAMES, claude_displaces_agents=True)["entries"] if e["kind"] == "import"}


def _reach_imports(tree: WorkTree) -> set[str]:
    profile = SimpleNamespace(guidance_names=NAMES, import_max_depth=None, follows_imports=True)
    graph = ImportGraph(tree, {f: [] for f in ("CLAUDE.md", *TARGETS)}, profile)
    return set(graph.edges.get("CLAUDE.md", []))


CHANGED = [
    ("@a.md\n> ```\n> @b.md\n> ```\n", {"a.md"}),
    ("@a.md\n\n- ```\n  @b.md\n\n  x\n  ```\n", {"a.md"}),
    ("@a.md\n\n1. ~~~\n   @b.md\n   ~~~\n", {"a.md"}),
]
KEPT = [
    ("```\n@b.md\n    ```\n@c.md\n", set()),
    ("````\n@b.md\n```\n@c.md\n````\n@a.md\n", {"a.md"}),
    ("~~~\n@b.md\n~~~\n@a.md\n", {"a.md"}),
    ("```\n@b.md\u2028```\n@c.md\n```\n@a.md\n", {"a.md"}),
]


@pytest.mark.parametrize(("claude", "want"), CHANGED, ids=["block-quote", "list-item", "ordered-item-tilde"])
def test_an_import_in_a_quoted_or_list_item_fence_is_not_followed(tmp_path, claude, want):
    """#1672, #2049: a fence in a block quote or a list item is code, so its @path is no import, for the budget and
    for the reach probe's import graph alike."""
    tree = _tree(tmp_path / "r", claude)
    assert _budget_imports(tree) == want
    assert _reach_imports(tree) == want


@pytest.mark.parametrize(("claude", "want"), KEPT,
                         ids=["closer-indented-four-columns", "longer-fence", "tilde-fence", "line-separator"])
def test_the_top_level_fences_hide_what_they_hid(tmp_path, claude, want):
    """#1672, #2049: a closing run four columns in closes nothing, a longer fence closes only on one as long, and a
    ``\\u2028`` ends no line, as before the move."""
    tree = _tree(tmp_path / "r", claude)
    assert _budget_imports(tree) == want
    assert _reach_imports(tree) == want


def test_an_import_in_indented_code_is_still_followed(tmp_path):
    """#1672, #2049: only fenced blocks are blanked; an @path in an indented code block is followed, as it was (an
    open question of the PR that moved the reader)."""
    tree = _tree(tmp_path / "r", "Intro.\n\n    @a.md\n")
    assert _budget_imports(tree) == {"a.md"}
    assert _reach_imports(tree) == {"a.md"}


def test_a_code_span_does_not_run_across_a_blanked_fence(tmp_path):
    """#1672, #2049: a fence's lines are blank, not removed, so a backtick before it does not pair with one after it
    and hide the import between them."""
    tree = _tree(tmp_path / "r", "a `x\n```\ncode\n```\n@a.md y` z\n")
    assert _budget_imports(tree) == {"a.md"}
    assert _reach_imports(tree) == {"a.md"}
