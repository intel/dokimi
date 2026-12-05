# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Every exit code of the package is a name from dokimi/exit_codes.py, the one table (R6-7).

``sys.exit(2)`` and ``sys.exit(EXIT_USAGE)`` end the process the same way, but only the name says what
the 2 means, and a renumbering of the table would not reach a literal. The scan reads the AST, so a
comment or a string that mentions a number is not a site.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
TABLE = PACKAGE / "exit_codes.py"


def _int_codes(node: ast.AST) -> list[int]:
    """The integer literals an exit code can be: the node itself, or either arm of a conditional."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _int_codes(node.body) + _int_codes(node.orelse)
    return []


_PROCESS_EXIT_ATTRS = {"exit", "_exit"}  # sys.exit, os._exit, parser.exit (argparse ends the process too)
_PROCESS_EXIT_NAMES = {"SystemExit", "exit", "quit"}


def _is_process_exit(func: ast.expr) -> bool:
    if isinstance(func, ast.Attribute):
        return func.attr in _PROCESS_EXIT_ATTRS
    return isinstance(func, ast.Name) and func.id in _PROCESS_EXIT_NAMES


def literal_exit_sites(path: Path) -> list[int]:
    """The line of each process exit whose code is an integer literal, bare or as an arm of a conditional.

    A helper that ends the process with its ``code=`` argument (``save_artifact_or_exit``) counts too.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines = [node.lineno for node in ast.walk(tree)
             if isinstance(node, ast.Call) and _is_process_exit(node.func)
             and node.args and _int_codes(node.args[0])]
    lines += [node.lineno for node in ast.walk(tree)
              if isinstance(node, ast.Call) and any(k.arg == "code" and _int_codes(k.value) for k in node.keywords)]
    return sorted(lines)


def test_no_module_exits_with_a_literal_code():
    sites = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == TABLE:
            continue
        lines = literal_exit_sites(path)
        if lines:
            sites[str(path.relative_to(PACKAGE.parent))] = lines
    assert sites == {}, "exit with a name from dokimi/exit_codes.py, not a number: " + repr(sites)


def test_the_error_code_table_names_its_exit_codes():
    tree = ast.parse((PACKAGE / "cli_output.py").read_text(encoding="utf-8"))
    table = next(node.value for node in tree.body
                 if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "EXIT_OF_ERROR" for t in node.targets))
    assert isinstance(table, ast.Dict)
    not_names = [line for line, v in enumerate(table.values, 1) if not isinstance(v, ast.Name)]
    assert not_names == [], "EXIT_OF_ERROR values must be exit_codes names, not expressions or numbers"
