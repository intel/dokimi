# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``candidate_tests`` of scripts/mutate_changed.py counts a test file that reaches the CLI through a helper of tests/ (#2228)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mutate_changed.py"
_spec = importlib.util.spec_from_file_location("mutate_changed", _SCRIPT)
assert _spec and _spec.loader
mc = importlib.util.module_from_spec(_spec)
sys.modules["mutate_changed"] = mc
_spec.loader.exec_module(mc)

COMMAND = ["dokimi/dokimi/commands/repo_scan.py"]
MODULE = ["dokimi/dokimi/repos/l0/adapters.py"]


def _write(tmp: Path, name: str, text: str) -> None:
    (tmp / name).write_text(text, encoding="utf-8")


def test_a_file_importing_a_helper_that_imports_the_cli_at_the_top_is_a_candidate(tmp_path: Path) -> None:
    """Issue #2228, fix option 1: a test file that imports a helper module of tests/ which imports dokimi.cli reaches the CLI."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_via_helper.py", "from fixture import build_parser\n")
    _write(tmp_path, "test_plain.py", "import json\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_via_helper.py"]


def test_a_helper_that_imports_the_cli_inside_a_function_counts(tmp_path: Path) -> None:
    """Issue #2228: cli_parser of repo_eval_fixture.py imports dokimi.cli inside the function."""
    _write(tmp_path, "fixture.py", "def cli_parser():\n    from dokimi.cli import build_parser\n    return build_parser()\n")
    _write(tmp_path, "test_a.py", "from fixture import cli_parser\n")
    _write(tmp_path, "test_b.py", "import fixture\n")
    _write(tmp_path, "test_c.py", "from tests.fixture import cli_parser\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]


def test_a_helper_that_imports_dokimi_cli_as_a_name_of_dokimi_counts(tmp_path: Path) -> None:
    """Issue #2228: the helpers the script reads include ``from dokimi import cli``."""
    _write(tmp_path, "fixture.py", "from dokimi import cli\n")
    _write(tmp_path, "test_a.py", "from tests import fixture\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py"]


def test_a_helper_that_imports_the_cli_with_import_counts_and_one_that_imports_cli_flags_does_not(tmp_path: Path) -> None:
    """Issue #2228: ``import dokimi.cli`` in a helper reaches the CLI; ``import dokimi.cli_flags`` is another module."""
    _write(tmp_path, "dotted.py", "import dokimi.cli as c\n")
    _write(tmp_path, "flags.py", "import dokimi.cli_flags\n")
    _write(tmp_path, "test_a.py", "import dotted\n")
    _write(tmp_path, "test_b.py", "import flags\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py"]


def test_a_helper_that_does_not_import_the_cli_does_not_count(tmp_path: Path) -> None:
    """Issue #2228: only a helper that imports dokimi.cli reaches it; dokimi.cli_flags is another module."""
    _write(tmp_path, "plain.py", "import json\nfrom dokimi.cli_flags import add\n")
    _write(tmp_path, "test_a.py", "from plain import x\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == []


def test_a_helper_two_levels_away_does_not_count(tmp_path: Path) -> None:
    """Issue #2228: one level of the test package's own imports, no more."""
    _write(tmp_path, "inner.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "outer.py", "from inner import build_parser\n")
    _write(tmp_path, "test_a.py", "from outer import build_parser\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == []


def test_a_name_in_a_string_or_a_comment_of_a_helper_does_not_count(tmp_path: Path) -> None:
    """Issue #2228: the imports are read with ast, so a name in a string or a comment is not an import."""
    _write(tmp_path, "texty.py", '"""Drives dokimi.cli."""\n# import dokimi.cli\nNAME = "from dokimi import cli"\n')
    _write(tmp_path, "test_a.py", "from texty import NAME\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == []


def test_a_name_of_a_helper_in_a_string_of_a_test_file_does_not_count(tmp_path: Path) -> None:
    """Issue #2228: the test file's import of the helper is read with ast too."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_a.py", 'TEXT = "from fixture import build_parser"  # import fixture\n')
    assert mc.candidate_tests(COMMAND, tmp_path) == []


def test_the_rule_is_not_applied_to_a_changed_module_outside_commands(tmp_path: Path) -> None:
    """Issue #2228: a PR that changes repos/l0/adapters.py alone gets no test that reaches it only through the CLI."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_via_helper.py", "from fixture import build_parser\n")
    _write(tmp_path, "test_direct.py", "from dokimi.repos.l0 import adapters\n")
    assert mc.candidate_tests(MODULE, tmp_path) == ["tests/test_direct.py"]
    assert mc.candidate_tests(MODULE + COMMAND, tmp_path) == ["tests/test_direct.py", "tests/test_via_helper.py"]


def test_a_file_that_reaches_the_cli_through_a_helper_comes_after_the_importers_of_the_module(tmp_path: Path) -> None:
    """The docstring of candidate_tests: the files that reach a command only through the CLI come last."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_a_helper.py", "from fixture import build_parser\n")
    _write(tmp_path, "test_b_direct.py", "from dokimi.commands import repo_scan\n")
    _write(tmp_path, "test_repo_scan_named.py", "from dokimi.commands import repo_scan\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == [
        "tests/test_repo_scan_named.py", "tests/test_b_direct.py", "tests/test_a_helper.py"]


def test_a_helper_that_does_not_parse_makes_its_importers_candidates_to_be_listed_as_not_run(tmp_path: Path) -> None:
    """Issue #2228: a file that cannot be parsed is not skipped silently; its importer runs and is listed as failing to collect."""
    _write(tmp_path, "broken.py", "def (:\n")
    _write(tmp_path, "test_a.py", "from broken import x\n")
    _write(tmp_path, "test_b.py", "import json\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py"]


def test_a_test_file_that_does_not_parse_is_a_candidate_when_a_helper_reaches_the_cli(tmp_path: Path) -> None:
    """Issue #2228: a test file that cannot be parsed is listed rather than skipped."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_a.py", "def (:\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py"]


@pytest.mark.parametrize("text", ["from . import fixture\n", "from .fixture import build_parser\n"])
def test_a_relative_import_of_a_helper_counts(tmp_path: Path, text: str) -> None:
    """Issue #2228: the helper is found however the test package imports it."""
    _write(tmp_path, "fixture.py", "from dokimi.cli import build_parser\n")
    _write(tmp_path, "test_a.py", text)
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_a.py"]


def test_a_file_importing_a_helper_of_another_test_file_that_imports_the_cli_is_a_candidate(tmp_path: Path) -> None:
    """test_catalog_novelty_call_cap.py calls _sweep of test_catalog_novelty.py, which runs build_parser()."""
    _write(tmp_path, "test_owner.py", "def _sweep():\n    from dokimi.cli import build_parser\n    return build_parser()\n")
    _write(tmp_path, "test_user.py", "from test_owner import _sweep\n")
    _write(tmp_path, "test_plain.py", "import json\n")
    assert mc.candidate_tests(COMMAND, tmp_path) == ["tests/test_owner.py", "tests/test_user.py"]
