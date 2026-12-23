# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Test files that reach ``dokimi.cli`` through a helper module of ``tests/``, for ``mutate_changed.py``."""

from __future__ import annotations

import ast
from pathlib import Path


def _names_cli(tree: ast.AST) -> bool:
    """``import dokimi.cli``, ``from dokimi import cli`` or ``from dokimi.cli import x``, at the top or in a function."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name == "dokimi.cli" or a.name.startswith("dokimi.cli.") for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and not node.level:
            if node.module == "dokimi.cli" or (node.module or "").startswith("dokimi.cli."):
                return True
            if node.module == "dokimi" and any(a.name == "cli" for a in node.names):
                return True
    return False


def _parse(path: Path) -> ast.AST | None:
    """The syntax tree of ``path``; ``None`` when it cannot be read or parsed."""
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None


def cli_helpers(tests_dir: Path) -> set[str]:
    """Module names of the files of ``tests_dir`` that import ``dokimi.cli``.

    A ``test_`` file counts too: another test file can call its helpers (``_sweep``, ``_run``). A helper that cannot be read or parsed is counted: a test file importing it fails to collect,
    and the coverage pass lists that file as not run.
    """
    out = set()
    for f in sorted(tests_dir.glob("*.py")):
        tree = _parse(f)
        if tree is None or _names_cli(tree):
            out.add(f.stem)
    return out


def imports_helper(text: str, helpers: set[str]) -> bool:
    """Whether the test file ``text`` imports a module of ``helpers``, found with ``ast``; true when it does not parse.

    ``import h``, ``import tests.h``, ``from h import x``, ``from tests.h import x``, ``from tests import h`` and
    ``from . import h`` count. A name in a string or a comment does not. A file that does not parse is
    counted so that it is run and listed as failing to collect.
    """
    if not helpers:
        return False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return True
    named = helpers | {f"tests.{h}" for h in helpers}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name in named for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.module in named:
                return True
            if node.module in (None, "tests") and any(a.name in helpers for a in node.names):
                return True
    return False
