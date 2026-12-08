# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A tree with a file pytest collects by default selects the pytest adapter (contract §8, detection paragraph)."""

from __future__ import annotations

import pytest

from tests.test_repo_l0_cases import _both, _scan, _verdicts

GUIDE = "- Run `pytest pkg/tests`, or one file with `pytest pkg/tests/test_cor.py`.\n"
CLAIM = ("pytest_path", "pkg/tests/test_cor.py")


def _detect(tmp_path, files: dict[str, str], guide: str = GUIDE):
    return _scan(tmp_path, guide, files, build_systems=())


@pytest.mark.parametrize("name", ["pkg/tests/test_core.py", "pkg/tests/core_test.py", "a/b/c/d/test_deep.py",
                                  "test_top.py"])
def test_a_default_collected_test_file_selects_pytest(tmp_path, name):
    payload = _detect(tmp_path, {name: ""})
    assert payload["adapters"] == ["pytest"] and payload["adapters_detected"] is True


def test_a_misspelled_test_file_fails_with_defaults(tmp_path):
    payload = _detect(tmp_path, {"pkg/__init__.py": "", "pkg/tests/__init__.py": "", "pkg/tests/test_core.py": ""})
    assert _verdicts(payload)[CLAIM] == "fail"
    assert _verdicts(payload)[("pytest_path", "pkg/tests")] == "ok"


@pytest.mark.parametrize("name", ["latest.py", "test.py", "testing.py", "my_tests.py", "test_x.txt", "test_x.pyc"])
def test_a_name_pytest_does_not_collect_selects_nothing(tmp_path, name):
    payload = _detect(tmp_path, {f"pkg/{name}": ""})
    assert payload["adapters"] == []


def test_a_directory_named_like_a_test_file_is_no_test_file(tmp_path):
    payload = _detect(tmp_path, {"pkg/test_x.py/data.txt": "", "pkg/core_test.py/data.txt": ""})
    assert payload["adapters"] == []


def test_a_link_to_a_directory_named_like_a_test_file_is_no_test_file(tmp_path):
    files = {"AGENTS.md": GUIDE, "data/readme.txt": ""}
    for payload in _both(tmp_path, files, {"test_alias.py": "data", "pkg/alias_test.py": "../data"}, build_systems=()):
        assert payload["adapters"] == []


def test_a_link_to_a_test_file_selects_pytest(tmp_path):
    files = {"AGENTS.md": GUIDE, "data/real.py": ""}
    for payload in _both(tmp_path, files, {"test_alias.py": "data/real.py"}, build_systems=()):
        assert payload["adapters"] == ["pytest"]


def test_guidance_without_a_pytest_command_gains_no_claim(tmp_path):
    guide = "- Build with `make all`; see `pkg/tests/test_cor.py`.\n"
    files = {"pkg/tests/test_core.py": "", "Makefile": "all:\n"}
    with_tests = _detect(tmp_path / "a", files, guide)
    without = _detect(tmp_path / "b", {"Makefile": "all:\n", "pkg/tests/data.txt": ""}, guide)
    assert [c["claim"] for c in with_tests["claims"] if c["kind"].startswith("pytest")] == []
    assert with_tests["counts"] == without["counts"]


def test_declared_build_systems_still_replace_detection(tmp_path):
    payload = _scan(tmp_path, GUIDE, {"pkg/tests/test_core.py": ""}, build_systems=["make"])
    assert payload["adapters"] == ["make"] and payload["adapters_detected"] is False
