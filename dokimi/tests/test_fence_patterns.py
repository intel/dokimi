# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The package modules that define a code fence pattern of their own, with a list that only shrinks (#1672, step 5).

The rule: a module defines one when a string literal in the pattern argument of a `re` call (`re.compile`,
`re.match`, `re.search`, `re.fullmatch`, `re.findall`, `re.finditer`, `re.sub`, `re.subn`, `re.split`) holds a
run of three backticks or tildes, or a run of one repeated three or more times (`` `{3 ``, `~{3`, `[`~]{3`).
A fence read through `dokimi.markdown_blocks` needs none. The rule misses a fence found with a `str` method
(`line.startswith("```")`, `text.find("```json")`) and a pattern assembled from a name; those do not count.
The modules are the lines of tests/data/fence_pattern_modules.txt: a module not on it that defines a pattern
fails, and so does a listed one that no longer does.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
LISTED = Path(__file__).resolve().parent / "data" / "fence_pattern_modules.txt"
# The list only shrinks: a module added to it changes this count, so review sees it.
LISTED_MODULES = 12

_RE_CALLS = frozenset({"compile", "match", "search", "fullmatch", "findall", "finditer", "sub", "subn", "split"})
_FENCE_SPELLING = re.compile(r"```|~~~|`\{3|~\{3|\[[`~]{2}\]\{3")


def _pattern_literals(call: ast.Call) -> list[str]:
    if not call.args:
        return []
    return [n.value for n in ast.walk(call.args[0]) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def defines_fence_pattern(source: str) -> bool:
    """Whether ``source`` defines a fence pattern by the rule of this file's docstring."""
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _RE_CALLS
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
                and any(_FENCE_SPELLING.search(s) for s in _pattern_literals(node))):
            return True
    return False


def _found() -> list[str]:
    return sorted(p.relative_to(PACKAGE.parent).as_posix() for p in PACKAGE.rglob("*.py")
                  if defines_fence_pattern(p.read_text(encoding="utf-8")))


def _listed() -> list[str]:
    return [ln.strip() for ln in LISTED.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]


def test_the_modules_that_define_a_fence_pattern_are_the_listed_ones() -> None:
    """#1672, step 5: a new module with a fence pattern of its own fails; a listed one that lost its pattern too."""
    found, listed = set(_found()), set(_listed())
    new = sorted(found - listed)
    gone = sorted(listed - found)
    assert not new, f"{new}: read fences through dokimi.markdown_blocks instead of a pattern of their own"
    assert not gone, f"{gone}: no fence pattern of its own now, delete its line in {LISTED.name} and lower LISTED_MODULES"


def test_the_list_only_shrinks() -> None:
    """#1672, step 5: the count of listed modules is pinned, so a line added to the list shows in review."""
    listed = _listed()
    assert len(set(listed)) == len(listed)
    assert len(listed) == LISTED_MODULES, f"{len(listed)} listed modules, LISTED_MODULES is {LISTED_MODULES}"


@pytest.mark.parametrize(("source", "counted"), [
    ('import re\nF = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")\n', True),
    ('import re\nF = re.compile(r"^\\s*(```+|~~~+)")\n', True),
    ('import re\nF = re.compile(r"[`~]{3,}")\n', True),
    ('import re\nF = re.compile("~{3}" "x")\n', True),
    ('import re\ndef f(a):\n    return re.findall(r"```json\\s*(.*?)```", a, re.S)\n', True),
    ('import re\ndef f(t):\n    return re.sub(r"~{3,}", "", t)\n', True),
    ('def f(line):\n    return line.strip().startswith("```")\n', False),
    ('def f(text):\n    return text.find("```json")\n', False),
    ('import re\nP = "```"\nF = re.compile(P)\n', False),
    ('import re\nF = re.compile(r"^-{3,}\\s*$")\n', False),
    ('import re\nF = re.compile(r"`+")\n', False),
    ('PROMPT = """End with a ```json block."""\n', False),
    ('import re\nF = re.compile(r"x", "```")\n', False),
    ('import regex\nF = regex.compile(r"`{3,}")\n', False),
], ids=["braces", "runs", "class", "concatenated", "findall", "sub", "startswith", "find", "named", "dashes",
        "one-backtick", "prompt-text", "not-the-pattern-argument", "other-module"])
def test_the_rule_counts_a_fence_in_a_re_pattern_only(source: str, counted: bool) -> None:
    """#1672, step 5: the forms the rule counts and the ones it misses, as its docstring names them."""
    assert defines_fence_pattern(source) is counted
