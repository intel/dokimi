# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repo evaluation contract §8.1, test runners declared in CI steps and standalone modules
(``dokimi.repos.environment.workflow_tests``)."""

from __future__ import annotations

import json

import pytest

from dokimi.repos.environment import inspect_repo
from dokimi.repos.source import WorkTree
from tests.test_repo_environment import _repo


def _inspect(tmp_path, *steps, extra=None):
    workflow = {"defaults": {"run": {"working-directory": "pkg"}},
                "jobs": {"check": {"steps": list(steps)}}}
    _repo(tmp_path, {".github/workflows/check.yml": json.dumps(workflow),
                     "pkg/helper.spec.ts": "// runner unknown\n",
                     "pkg/local_check.py": "import unittest as u\nif __name__ == '__main__':\n    u.main()\n",
                     **(extra or {})})
    return inspect_repo(WorkTree(tmp_path))


def test_workflow_declares_standalone_runners_and_respects_working_directories(tmp_path):
    payload = _inspect(tmp_path, {"run": "uv run local_check.py"}, {"run": "node --test", "working-directory": "."})
    tests = [c for c in payload["checks"] if c["kind"] == "test"]
    # ``pkg`` has no project marker, so both steps are checks of the root project (§8.1: per project root)
    assert [(c["ecosystem"], c["name"], c["directory"]) for c in tests] == [
        ("node", "node --test", "."), ("python", "unittest", ".")]
    assert all(c["basis"] == "declared" and c["evidence"] == ".github/workflows/check.yml" for c in tests)
    assert "checks.test.runner-unknown" not in {f["rule"] for f in payload["findings"]}


@pytest.mark.parametrize("command", ["python3 -m unittest discover", "uv run python -m unittest", "python3 local_check.py"])
def test_direct_unittest_invocations(tmp_path, command):
    payload = _inspect(tmp_path, {"run": command})
    assert any(c["name"] == "unittest" for c in payload["checks"])


@pytest.mark.parametrize("step", [
    {"name": "node --test", "run": "echo node --test"}, {"uses": "node/test@v1"},
    {"run": "node --test --help"}, {"run": "node --test", "shell": "python"},
    {"run": "echo <<EOF\nnode --test\nEOF"}, {"run": "uv run missing.py"},
    {"run": "uv run local_check.py", "working-directory": "elsewhere"},
    {"run": "node --test", "working-directory": "../elsewhere"},
    {"run": "python other.py"}, {"run": "node --test", "working-directory": "${{ matrix.dir }}"},
    {"run": "local_check.py"}, {"run": "./bin/wrapper local_check.py"},
])
def test_unverified_workflow_text_leaves_runner_unknown(tmp_path, step):
    extra = {"pkg/other.py": '"""\nimport unittest\nif __name__ == "__main__":\n    unittest.main()\n"""',
             ".github/workflows/nested/check.yml": "jobs: {a: {steps: [{run: 'node --test'}]}}"}
    payload = _inspect(tmp_path, step, extra=extra)
    assert "checks.test.runner-unknown" in {f["rule"] for f in payload["findings"]}


@pytest.mark.parametrize("statement", ["import test from 'node:test'", 'const {test} = require("node:test")',
                                       "import 'node:test';", 'import"node:test"',
                                       "import {\n  test as check\n} from 'node:test';"])
def test_source_declared_runners_cite_the_test_module(tmp_path, statement):
    payload = _inspect(tmp_path, extra={
        "pkg/package.json": "{}", "pkg/client.test.mjs": statement,
        "pkg/test_example.py": "import unittest\nif __name__ == '__main__':\n    unittest.main()",
    })
    checks = [(c["name"], c["evidence"], c["directory"], c["basis"]) for c in payload["checks"] if c["kind"] == "test"]
    assert checks == [("node:test", "pkg/client.test.mjs", "pkg", "declared"),
                      ("unittest", "pkg/test_example.py", "pkg", "declared")]


def test_source_runner_ignores_examples_fixtures_and_python_mock_imports(tmp_path):
    payload = _inspect(tmp_path, extra={
        "pkg/demo.test.mjs": "// import t from 'node:test'\nconst s = `require('node:test')`;\nobj.require('node:test');",
        "tests/fixtures/real.test.mjs": "import t from 'node:test';",
        "pkg/test_mock.py": "import unittest.mock\nunittest.mock.Mock()\n",
    })
    # ``import unittest.mock`` is no ``unittest.main()``: the module is pytest's default file, never a unittest or node check
    assert [(c["name"], c["evidence"]) for c in payload["checks"] if c["kind"] == "test"] == [("pytest", "pkg/test_mock.py")]
    assert "checks.test.runner-unknown" not in {f["rule"] for f in payload["findings"]}


def _scan(tmp_path, files):
    from dokimi.repos.l0.core import Scan

    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return Scan(WorkTree(tmp_path), frozenset())


_MAIN = "import unittest\nif __name__ == '__main__':\n    unittest.main()\n"


@pytest.mark.parametrize(("text", "runs"), [
    (_MAIN, True),
    ("import os\nif __name__ == '__main__':\n    os.main()\n# unittest\n", False),  # only unittest's main
    ("x = 1\n", False), ("unittest(\n", False), ("import unittest\n", False),
])
def test_a_unittest_script_calls_unittest_main_under_the_main_guard(text, runs):
    from dokimi.repos.environment import workflow_tests
    assert workflow_tests._unittest_script(text) is runs


@pytest.mark.parametrize(("command", "runner"), [
    ("node --test test/", ("node", "node --test")),
    ("uv run local_check.py", ("python", "unittest")),
    ("uv run", None), ("python", None), ("uv run python", None),  # no script
    ("uv run run_tests", None),  # a script is a .py file
    ("uv run --frozen python -m unittest", ("python", "unittest")),  # options before the command are skipped
    ("uv run --with x local_check.py", ("python", "unittest")), ("uv run --with=x -p 3.12 local_check.py", ("python", "unittest")),
    ("uv run --directory sub local_check.py", None), ("uv run --project=sub local_check.py", None),  # another directory
    ("uv run --frozen", None),
    ("uv run --module python -m unittest", None), ("uv run -m unittest", ("python", "unittest")),  # uv runs a module
    ("uv run --script local_check.py", None), ("uv run --frozen -- python -m unittest", ("python", "unittest")),
    ('node --test "tests/smoke.test.js"', ("node", "node --test")), ("node --test 'a b.js'", None),  # shell quotes
    ('node --test "$DIR"', None), ("node --test 'open", None), ("node --test\nrm -rf x", None),
    ("python dist/generated/check.py", None),  # a generated file is not the project's runner
    ("node --test -h", None), ("node --test --version", None),
])
def test_a_command_names_a_runner_only_with_a_test_target(tmp_path, command, runner):
    from dokimi.repos.environment import workflow_tests
    scan = _scan(tmp_path, {"local_check.py": _MAIN, "run_tests": _MAIN, "dist/generated/check.py": _MAIN})
    assert workflow_tests._runner(scan, command, ".") == runner


def test_python_test_is_false_without_a_runner():
    from dokimi.repos.environment import workflow_tests
    assert workflow_tests._python_test(None, ["make"], False, ".") is False
    assert workflow_tests._python_test(None, ["python"], False, ".") is False


@pytest.mark.parametrize(("shell", "read"), [
    ("bash", True), ("sh", True), ("pwsh", True), ("powershell", True), ("cmd", True), ("python", False),
])
def test_a_step_is_read_only_in_a_command_shell(shell, read):
    from dokimi.repos.environment import workflow_tests
    workflow = {"jobs": {"a": {"steps": [{"run": "node --test", "shell": shell}]}}}
    assert list(workflow_tests._steps(workflow)) == ([("node --test", ".")] if read else [])


def test_a_step_without_a_text_directory_is_not_read():
    from dokimi.repos.environment import workflow_tests
    assert list(workflow_tests._steps({"jobs": {"a": {"steps": [{"run": "node --test", "working-directory": 5}]}}})) == []


def test_a_working_directory_outside_plain_path_characters_is_not_read(tmp_path):
    from dokimi.repos.environment import workflow_tests
    workflow = {"jobs": {"a": {"steps": [{"run": "node --test", "working-directory": "my dir"}]}}}
    scan = _scan(tmp_path, {".github/workflows/a.yml": json.dumps(workflow), "my dir/a.test.mjs": "x\n"})
    assert list(workflow_tests._workflow_runners(scan)) == []


@pytest.mark.parametrize("name", ["pkg/a.test.js", "pkg/a.test.mjs", "pkg/a.test.cjs"])
def test_a_node_test_module_of_each_script_kind_declares_the_runner(tmp_path, name):
    """The evidence directory is the deepest project root that holds the module."""
    from dokimi.repos.environment import workflow_tests
    scan = _scan(tmp_path, {name: "const t = require('node:test');\n", "aaa/x.test.ts": "import t from 'node:test'\n"})
    assert list(workflow_tests.test_runners(scan, [".", "pkg", "zzzzzz"], frozenset())) == [("node", name, "node:test", "pkg")]


def test_each_project_root_gets_its_own_standalone_test_check(tmp_path):
    """§8.1: the checks are per project root, so a second package is not dropped for the first one's runner."""
    from dokimi.repos.environment import workflow_tests
    unittest_main = "import unittest\nif __name__ == '__main__':\n    unittest.main()\n"
    scan = _scan(tmp_path, {"pkg-a/test_a.py": unittest_main, "pkg-b/test_b.py": unittest_main,
                            "web-a/a.test.mjs": "import test from 'node:test'\n",
                            "web-b/b.test.mjs": "import test from 'node:test'\n"})
    roots = [".", "pkg-a", "pkg-b", "web-a", "web-b"]
    assert list(workflow_tests.test_runners(scan, roots, frozenset())) == [
        ("python", "pkg-a/test_a.py", "unittest", "pkg-a"), ("python", "pkg-b/test_b.py", "unittest", "pkg-b"),
        ("node", "web-a/a.test.mjs", "node:test", "web-a"), ("node", "web-b/b.test.mjs", "node:test", "web-b")]


def test_a_workflow_with_an_impossible_date_is_skipped_not_fatal(tmp_path):
    """YAML reads ``2026-02-30`` as a timestamp and raises ValueError; the inspection goes on without that workflow."""
    from dokimi.repos.environment import workflow_tests
    scan = _scan(tmp_path, {".github/workflows/ci.yml":
                            "on: push\nenv: {RELEASE_DATE: 2026-02-30}\njobs:\n  t:\n    steps:\n      - run: node --test\n"})
    assert list(workflow_tests._workflow_runners(scan)) == []


@pytest.mark.parametrize(("text", "runs"), [
    ("const t = require('node:test');\n", True),
    ("const t = require ( 'node:test' );\n", True),
    ("obj.require('node:test');\n", False),
    ("const client = { require: x => x };\nclient . require('node:test');\n", False),
    ("client /* call */ .\n  require('node:test');\n", False),
    ("client?. require('node:test');\n", False),
], ids=["require", "spaced-require", "property", "spaced-property", "comment-between", "optional-chain"])
def test_a_property_require_of_node_test_is_no_runner(text, runs):
    """A property call is never Node's ``require``, whatever spaces or comments sit after the dot."""
    from dokimi.repos.environment.workflow_tests import _node_test_script
    assert _node_test_script(text) is runs


def test_a_test_check_in_one_root_does_not_hide_another_roots_runner(tmp_path):
    """§8.1: the fallback is decided per project root. A ``go.mod`` toolchain check in ``tools/`` keeps the root's
    ``node --test`` workflow runner."""
    workflow = {"jobs": {"check": {"steps": [{"run": "node --test"}]}}}
    _repo(tmp_path, {".github/workflows/check.yml": json.dumps(workflow), "package.json": "{}",
                     "a.test.js": "const test = require('node:test');\n", "tools/go.mod": "module tools\n"})
    payload = inspect_repo(WorkTree(tmp_path))
    tests = [(c["ecosystem"], c["name"], c["directory"]) for c in payload["checks"] if c["kind"] == "test"]
    assert ("node", "node --test", ".") in tests and ("go", None, "tools") in tests


def test_a_workflow_runner_for_one_root_leaves_another_roots_test_module(tmp_path):
    from dokimi.repos.environment import workflow_tests
    workflow = {"jobs": {"a": {"steps": [{"run": "python -m unittest", "working-directory": "py"}]}}}
    scan = _scan(tmp_path, {".github/workflows/a.yml": json.dumps(workflow), "py/test_a.py": _MAIN,
                            "js/a.test.js": "const test = require('node:test');\n"})
    assert list(workflow_tests.test_runners(scan, [".", "js", "py"], frozenset())) == [
        ("python", ".github/workflows/a.yml", "unittest", "py"), ("node", "js/a.test.js", "node:test", "js")]
    assert list(workflow_tests.test_runners(scan, [".", "js", "py"], frozenset({"py", "js"}))) == []


@pytest.mark.parametrize("directory", ["missing/..", "${{ matrix.dir }}/..", "pkg/../.."])
def test_a_working_directory_that_hides_a_part_behind_dotdot_is_not_read(directory):
    """A ``..`` could leave a directory that is not there or not known, so the step names no runner."""
    from dokimi.repos.environment import workflow_tests
    workflow = {"jobs": {"a": {"steps": [{"run": "node --test", "working-directory": directory}]}}}
    assert list(workflow_tests._steps(workflow)) == []


@pytest.mark.parametrize("env", ["{COUNT: !!int ''}", "{RELEASE_DATE: 2026-02-30}", "{X: !!float ''}"])
def test_a_workflow_whose_value_does_not_fit_its_tag_is_skipped(tmp_path, env):
    """PyYAML raises IndexError or ValueError, not YAMLError, for these; the inspection goes on without the file."""
    from dokimi.repos.environment import workflow_tests
    scan = _scan(tmp_path, {".github/workflows/ci.yml": f"on: push\nenv: {env}\njobs:\n  t:\n    steps:\n      - run: node --test\n"})
    assert list(workflow_tests._workflow_runners(scan)) == []


def test_a_workflow_step_below_a_project_root_is_that_roots_check(tmp_path):
    """repo_environment.v1 ``directory`` is the project root: a step run in ``pkg/tests`` is ``pkg``'s check."""
    workflow = {"jobs": {"t": {"steps": [{"run": "node --test", "working-directory": "pkg/tests"}]}}}
    _repo(tmp_path, {".github/workflows/ci.yml": json.dumps(workflow), "pkg/package.json": "{}",
                     "pkg/tests/a.test.js": "const test = require('node:test');\n"})
    payload = inspect_repo(WorkTree(tmp_path))
    assert [(c["name"], c["directory"]) for c in payload["checks"] if c["kind"] == "test"] == [("node --test", "pkg")]


@pytest.mark.parametrize("name", ["test.mjs", "test-smoke.js", "smoke-test.cjs", "smoke_test.js", "pkg/test.js"])
def test_a_file_node_runs_by_default_can_declare_node_test(tmp_path, name):
    """``node --test`` runs ``test.mjs``, ``test-*.js`` and ``*-test.js`` without a pattern, so their import counts."""
    from dokimi.repos.environment import workflow_tests
    scan = _scan(tmp_path, {name: "import { test } from 'node:test';\ntest('smoke', () => {});\n"})
    assert [r[1] for r in workflow_tests.test_runners(scan, ["."], frozenset())] == [name]
