# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check that process exit statuses in the package are named (R6-7).

``sys.exit(2)`` and ``sys.exit(EXIT_USAGE)`` end the process the same way, but only the name says what
the 2 means. Commands share ``dokimi.exit_codes`` and standalone scripts define their statuses
locally. The AST scan checks exit calls and the local entry points that supply their statuses.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.exit_site_scan import exit_status_sites

PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
TABLE = PACKAGE / "exit_codes.py"


def _int_codes(node: ast.AST) -> list[int]:
    """The integer literals an exit code can be: the node itself, or either arm of a conditional."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _int_codes(node.body) + _int_codes(node.orelse)
    return []


def literal_exit_sites(path: Path) -> list[int]:
    """The line of each process exit whose code is an integer literal, bare or as an arm of a conditional.

    A helper that ends the process with its ``code=`` argument (``save_artifact_or_exit``) counts too.
    For a local function returning the status to an exit call, the conventional success return of 0 is allowed.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines = set()
    for call, statuses, returns in exit_status_sites(tree):
        if any(_int_codes(status) for status in statuses):
            lines.add(call.lineno)
        lines.update(result.lineno for result in returns if result.value is not None and any(_int_codes(result.value)))
    lines.update(node.lineno for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and any(k.arg == "code" and _int_codes(k.value) for k in node.keywords))
    return sorted(lines)


@pytest.mark.parametrize("source", [
    "import builtins\nraise builtins.SystemExit(2)\n",
    "from builtins import SystemExit as Stop\nraise Stop(2)\n",
    "from sys import exit as bye\nbye(2)\n",
    "import sys\nbye = sys.exit\nbye(2)\n",
])
def test_literal_exit_sites_resolves_exit_aliases(tmp_path, source):
    path = tmp_path / "script.py"
    path.write_text(source, encoding="utf-8")
    assert literal_exit_sites(path) == [len(source.splitlines())]


def test_literal_exit_sites_reads_argparse_status_keyword(tmp_path):
    path = tmp_path / "script.py"
    path.write_text(
        "import argparse\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.exit(message='bad input', status=2)\n"
        "parser.exit(status=EXIT_USAGE)\n"
        "other(status=2)\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == [3]


def test_literal_exit_sites_reads_returns_from_local_entry_point(tmp_path):
    path = tmp_path / "script.py"
    path.write_text(
        "from sys import exit as bye\n"
        "def other():\n"
        "    return 11\n"
        "def main():\n"
        "    def nested():\n"
        "        return 12\n"
        "    if invalid_input():\n"
        "        return 2\n"
        "    return 1 if failed() else 0\n"
        "if __name__ == '__main__':\n"
        "    bye(main())\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == [8, 9]


def test_literal_exit_sites_respects_the_entry_point_binding(tmp_path):
    path = tmp_path / "script.py"
    path.write_text(
        "def main():\n"
        "    return 2\n"
        "def run():\n"
        "    def main():\n"
        "        return 0\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == []


def test_no_module_exits_with_a_literal_code():
    sites = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == TABLE:
            continue
        lines = literal_exit_sites(path)
        if lines:
            sites[str(path.relative_to(PACKAGE.parent))] = lines
    assert sites == {}, "use a named exit status: " + repr(sites)


def test_the_error_code_table_names_its_exit_codes():
    tree = ast.parse((PACKAGE / "cli_output.py").read_text(encoding="utf-8"))
    table = next(node.value for node in tree.body
                 if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "EXIT_OF_ERROR" for t in node.targets))
    assert isinstance(table, ast.Dict)
    not_names = [line for line, v in enumerate(table.values, 1) if not isinstance(v, ast.Name)]
    assert not_names == [], "EXIT_OF_ERROR values must be exit_codes names, not expressions or numbers"
