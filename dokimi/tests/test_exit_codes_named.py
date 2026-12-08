# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check that process exit statuses in the package are named (R6-7).

``sys.exit(2)`` and ``sys.exit(EXIT_USAGE)`` end the process the same way, but only the name says what
the 2 means. Package commands share ``dokimi.exit_codes``. The AST scan checks exit calls and the
local entry points that supply their statuses.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.exit_site_scan import exit_sites, literal_exit_status_lines

PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
TABLE = PACKAGE / "exit_codes.py"
QUICKSTART = PACKAGE.parent / "docs" / "quickstart.md"


def literal_exit_sites(path: Path, *, package_root: Path = PACKAGE) -> list[int]:
    """Exit call and entry-point return lines that use literal statuses, including through an assignment.

    Includes the CLI output helpers' ``code`` argument, by keyword or position.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = None
    if path.is_relative_to(package_root):
        package = ".".join(("dokimi", *path.relative_to(package_root).parent.parts))
    return sorted(set(literal_exit_status_lines(tree, package=package)))


@pytest.mark.parametrize("source", [
    "import builtins\nraise builtins.SystemExit(2)\n",
    "from builtins import SystemExit as Stop\nraise Stop(2)\n",
    "from builtins import quit as bye\nbye(code=2)\n",
    "from sys import exit as bye\nbye(2)\n",
    "import sys\nbye = sys.exit\nbye(2)\n",
    "import sys\nsys.exit(-1)\n",
])
def test_literal_exit_sites_resolves_exit_aliases(tmp_path, source):
    path = tmp_path / "script.py"
    path.write_text(source, encoding="utf-8")
    assert literal_exit_sites(path) == [len(source.splitlines())]


@pytest.mark.parametrize("value", ["2", "2 if bad else 0"])
def test_literal_exit_sites_reads_assigned_status(tmp_path, value):
    path = tmp_path / "script.py"
    path.write_text(f"import sys\nstatus = {value}\nsys.exit(status)\n", encoding="utf-8")
    assert literal_exit_sites(path) == [3]


def test_literal_exit_sites_allows_success_status(tmp_path):
    path = tmp_path / "script.py"
    path.write_text("import sys\nstatus = 0\nsys.exit(status)\nsys.exit(0)\n", encoding="utf-8")
    assert literal_exit_sites(path) == []


@pytest.mark.parametrize("source", [
    "operation(code=200)\n",
    "from dokimi.commands._output import save_artifact_or_exit\n"
    "save_artifact_or_exit('arms', payload, path, code=0)\n",
    "from dokimi.commands._output import write_text_or_exit\n"
    "write_text_or_exit(path, text, 0)\n",
    "from dokimi.commands._output import write_text_or_exit\n"
    "write_text_or_exit(path, text, code=EXIT_USAGE if bad else 0)\n",
    "from somewhere import save_artifact_or_exit\nsave_artifact_or_exit(x, code=200)\n",
    "from dokimi.commands._output import save_artifact_or_exit\n"
    "def run(save_artifact_or_exit):\n"
    "    save_artifact_or_exit(x, code=200)\n",
])
def test_literal_exit_sites_ignores_unrelated_code_keywords_and_success(tmp_path, source):
    path = tmp_path / "script.py"
    path.write_text(source, encoding="utf-8")
    assert literal_exit_sites(path) == []


@pytest.mark.parametrize("source", [
    "from dokimi.commands._output import save_artifact_or_exit\n"
    "save_artifact_or_exit('arms', payload, path, code=2)\n",
    "from dokimi.commands import _output as output\n"
    "output.write_text_or_exit(path, text, code=2 if bad else 0)\n",
    "import dokimi.commands._output\n"
    "write = dokimi.commands._output.write_text_or_exit\n"
    "status = 2\n"
    "write(path, text, code=status)\n",
    "from dokimi.commands._output import write_text_or_exit\n"
    "write_text_or_exit(path, text, 2)\n",
    "from dokimi.commands._output import save_artifact_or_exit\n"
    "save_artifact_or_exit('arms', payload, path, 2)\n",
])
def test_literal_exit_sites_reads_output_helper_statuses(tmp_path, source):
    path = tmp_path / "script.py"
    path.write_text(source, encoding="utf-8")
    assert literal_exit_sites(path) == [len(source.splitlines())]
    assert exit_sites(ast.parse(source)) == []


@pytest.mark.parametrize("package, source, lines", [
    ("commands", "from ._output import write_text_or_exit as write\nwrite(path, text, code=2)\n", [2]),
    ("commands", "from . import _output\n_output.write_text_or_exit(path, text, code=2)\n", [2]),
    ("unrelated", "from ..commands import _output\n_output.write_text_or_exit(path, text, code=2)\n", [2]),
    ("unrelated", "from ._output import write_text_or_exit as write\nwrite(path, text, code=2)\n", []),
])
def test_literal_exit_sites_resolves_relative_helper_imports(tmp_path, package, source, lines):
    package_root = tmp_path / "dokimi"
    path = package_root / package / "script.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert literal_exit_sites(path, package_root=package_root) == lines


def test_literal_exit_sites_respects_status_scope_and_rebinding(tmp_path):
    path = tmp_path / "script.py"
    path.write_text(
        "import sys\n"
        "EXIT_USAGE = 2\n"
        "status = 1\n"
        "def using_parameter(status):\n"
        "    sys.exit(status)\n"
        "def using_named_status():\n"
        "    status = EXIT_USAGE\n"
        "    sys.exit(status)\n"
        "def using_literal():\n"
        "    status = 2\n"
        "    code = status\n"
        "    sys.exit(code)\n"
        "    code = EXIT_USAGE\n"
        "    sys.exit(code)\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == [12]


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
        "    status = 1 if failed() else 0\n"
        "    return status\n"
        "if __name__ == '__main__':\n"
        "    bye(main())\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == [8, 10]


def test_literal_exit_sites_reads_returns_through_an_assigned_status(tmp_path):
    path = tmp_path / "script.py"
    path.write_text(
        "import sys\n"
        "def main():\n"
        "    return 2\n"
        "rc = main()\n"
        "sys.exit(rc)\n",
        encoding="utf-8",
    )
    assert literal_exit_sites(path) == [3]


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


def test_the_quickstart_table_lists_the_named_exit_codes():
    import dokimi.exit_codes as exit_codes

    section = QUICKSTART.read_text(encoding="utf-8").split("\n## Exit codes\n", 1)[1].split("\n## ", 1)[0]
    documented = {int(code) for code in re.findall(r"^\| (\d+) \|", section, flags=re.MULTILINE)}
    named = {value for name, value in vars(exit_codes).items() if name.startswith("EXIT_")}
    assert documented == named | {0}
