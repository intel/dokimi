# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repo evaluation contract §8.1: a file pytest collects by default (``test_*.py``, ``*_test.py``) identifies ``pytest`` as
the runner of a project root still without a test check, by the rule of ``repo scan``'s pytest adapter."""

from __future__ import annotations

import subprocess

import pytest

from dokimi.repos.environment import inspect_repo
from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.pytest_files import has_test_file
from dokimi.repos.source import WorkTree

_PROJECT = "[build-system]\nrequires = ['setuptools']\n\n[project]\nname = 'pkg'\nversion = '0'\n"
_TEST = "def test_one():\n    assert True\n"
_UNITTEST_MAIN = "import unittest\nif __name__ == '__main__':\n    unittest.main()\n"


def _repo(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "toy"],
                   check=True)


def _tests(payload):
    return [(c["ecosystem"], c["name"], c["directory"], c["evidence"], c["basis"])
            for c in payload["checks"] if c["kind"] == "test"]


def _rules(payload):
    return {f["rule"] for f in payload["findings"]}


@pytest.mark.parametrize(("files", "evidence"), [
    ({"pkg/tests/test_one.py": _TEST}, "pkg/tests/test_one.py"),
    ({"pkg/foo_test.py": _TEST}, "pkg/foo_test.py"),
    ({"pkg/b_test.py": _TEST, "pkg/a/test_z.py": _TEST, "pkg/test_m.py": _TEST}, "pkg/a/test_z.py"),
    ({"pkg/test_.py": _TEST}, "pkg/test_.py"),
    ({"pkg/_test.py": _TEST}, "pkg/_test.py"),
], ids=["test-prefix", "test-suffix", "first-in-path-order", "empty-prefix-wildcard", "empty-suffix-wildcard"])
def test_a_default_collected_file_declares_pytest_for_the_root(tmp_path, files, evidence):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, **files})
    payload = inspect_repo(WorkTree(tmp_path))
    assert _tests(payload) == [("python", "pytest", ".", evidence, "declared")]
    assert "checks.test.runner-unknown" not in _rules(payload)


@pytest.mark.parametrize("files", [
    {"tests/helpers.py": "x = 1\n", "tests/__init__.py": ""},
    {"tests/fixtures/test_x.py": _TEST},
    {"tests/test_dir.py/data.txt": "x\n", "tests/conftest_helper.py": "x = 1\n"},
], ids=["no-default-name", "generated-path", "directory-named-test_dir.py"])
def test_a_file_pytest_does_not_collect_is_no_evidence(tmp_path, files):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, **files})
    payload = inspect_repo(WorkTree(tmp_path))
    assert not [c for c in _tests(payload) if c[1] == "pytest"]
    assert ("checks.test.runner-unknown" in _rules(payload)) is bool(payload["files"]["test_files"])


def test_a_link_to_a_directory_named_like_a_test_file_is_no_evidence(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "test_dir.py").symlink_to("pkg", target_is_directory=True)
    _repo(tmp_path, {"pyproject.toml": _PROJECT, "pkg/data.txt": "x\n"})
    payload = inspect_repo(WorkTree(tmp_path))
    assert payload["files"]["test_files"] == 1
    assert not _tests(payload)
    assert has_test_file(Scan(WorkTree(tmp_path), frozenset())) is False


def test_a_unittest_main_entry_point_keeps_unittest(tmp_path):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, "pkg/test_a.py": _UNITTEST_MAIN})
    assert _tests(inspect_repo(WorkTree(tmp_path))) == [("python", "unittest", ".", "pkg/test_a.py", "declared")]


@pytest.mark.parametrize("config", [{"pytest.ini": "[pytest]\n"}, {"pyproject.toml": _PROJECT + "[tool.pytest.ini_options]\n"}])
def test_a_declared_pytest_configuration_gets_no_second_check(tmp_path, config):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, "pkg/test_a.py": _TEST, **config})
    checks = _tests(inspect_repo(WorkTree(tmp_path)))
    assert len(checks) == 1
    assert checks[0][3] in {"pytest.ini", "pyproject.toml"}


def test_a_workflow_runner_keeps_its_root_and_no_pytest_check_is_added(tmp_path):
    workflow = "jobs:\n  t:\n    steps:\n      - run: python -m unittest discover\n"
    _repo(tmp_path, {".github/workflows/ci.yml": workflow, "pkg/test_a.py": _TEST})
    assert _tests(inspect_repo(WorkTree(tmp_path))) == [("python", "unittest", ".", ".github/workflows/ci.yml", "declared")]


def test_each_project_root_decides_for_itself(tmp_path):
    _repo(tmp_path, {"a/pyproject.toml": _PROJECT, "a/test_a.py": _TEST,
                     "b/package.json": '{"scripts": {"test": "jest"}}', "b/b.test.js": "x\n"})
    tests = _tests(inspect_repo(WorkTree(tmp_path)))
    assert [(c[1], c[2]) for c in tests if c[2] == "a"] == [("pytest", "a")]
    assert [c[2] for c in tests if c[2] == "b"] == ["b"] and not [c for c in tests if c[2] == "b" and c[1] == "pytest"]


@pytest.mark.parametrize("files", [
    {"pkg/tests/test_one.py": _TEST}, {"foo_test.py": _TEST}, {"tests/helpers.py": "x = 1\n", "tests/__init__.py": ""},
    {"tests/test_dir.py/data.txt": "x\n"}, {"src/a.py": "x = 1\n"}, {"pkg/test_one.py": _TEST, "web/a.test.js": "x\n"},
    {"pkg/test_.py": _TEST}, {"pkg/_test.py": _TEST},
], ids=["tests-dir", "suffix", "helpers", "directory", "no-tests", "mixed", "bare-test_", "bare-_test"])
def test_inspect_and_scan_share_the_default_collection_rule(tmp_path, files):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, **files})
    pytest_check = [c for c in _tests(inspect_repo(WorkTree(tmp_path))) if c[1] == "pytest"]
    assert bool(pytest_check) is has_test_file(Scan(WorkTree(tmp_path), frozenset()))


_WORKFLOW = ".github/workflows/ci.yml"


def _workflow(*runs, directory=None):
    extra = f"        working-directory: {directory}\n" if directory else ""
    return "jobs:\n  t:\n    steps:\n" + "".join(f"      - run: {run}\n{extra}" for run in runs)


@pytest.mark.parametrize("files", [{"pkg/tests/test_one.py": _TEST}, {"pkg/tests/helpers.py": "x = 1\n"}],
                         ids=["default-collected-file", "no-default-collected-file"])
def test_a_pytest_run_step_declares_pytest_for_its_root_with_the_workflow_as_evidence(tmp_path, files):
    _repo(tmp_path, {"pyproject.toml": _PROJECT, _WORKFLOW: _workflow("python -m pytest -v pkg/tests"), **files})
    payload = inspect_repo(WorkTree(tmp_path))
    assert _tests(payload) == [("python", "pytest", ".", _WORKFLOW, "declared")]
    assert "checks.test.runner-unknown" not in _rules(payload)


def test_a_pytest_step_below_a_project_root_is_that_roots_check(tmp_path):
    _repo(tmp_path, {"pkg/pyproject.toml": _PROJECT, "pkg/tests/helpers.py": "x = 1\n",
                     _WORKFLOW: _workflow("pytest -q", directory="pkg/tests")})
    assert _tests(inspect_repo(WorkTree(tmp_path))) == [("python", "pytest", "pkg", _WORKFLOW, "declared")]


@pytest.mark.parametrize("command", [
    "pytest", "pytest -q tests", "python -m pytest", "python3 -m pytest -v", "python3.12 -m pytest", "uv run pytest",
    "uv run python -m pytest", "uv run --frozen --with x pytest -q", "uv run -m pytest", 'pytest "tests/a.py"',
    "pytest -qkV tests", "pytest -kV", "pytest -qx", "pytest -mh tests",
])
def test_a_one_line_pytest_command_is_the_pytest_runner(tmp_path, command):
    from dokimi.repos.environment import workflow_tests

    scan = Scan(WorkTree(tmp_path), frozenset())
    assert workflow_tests._runner(scan, command, ".") == ("python", "pytest")


@pytest.mark.parametrize("command", [
    "pytest --version", "pytest --help", "python -m pytest -h", "pip install pytest", "pytest-cov tests",
    "python -m pytest-cov", "python -m pytestx", "mypy pytest", "python pytest", "echo pytest", "python -m pip install pytest",
    "uv run --directory x pytest", "uv run --project=x pytest", "uv run --script pytest", "uv run pip install pytest",
    "uv run", "pytest\nrm -rf x", "cd x && pytest", "pytest && echo done", "python2 -m pytest", "xpython -m pytest",
    "pytest $ARGS", "python -c pytest", "python tests.py pytest",
    "pytest -V", "python -m pytest --co", "pytest --collect-only tests", "pytest --collectonly", "uv run pytest -V",
    "pytest --fixtures", "pytest --funcargs", "python -m pytest --fixtures-per-test tests", "pytest --setup-plan",
    "uv run pytest --setup-only", "pytest -qV", "python -m pytest -qh", "uv run pytest -xqV tests",
])
def test_a_command_that_is_not_the_pytest_runner_declares_nothing(tmp_path, command):
    from dokimi.repos.environment import workflow_tests

    scan = Scan(WorkTree(tmp_path), frozenset())
    assert workflow_tests._runner(scan, command, ".") is None
