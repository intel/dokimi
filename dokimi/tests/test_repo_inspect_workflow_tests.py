# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repo evaluation contract §8.1, test runners declared in CI steps and standalone modules."""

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
                     "pkg/test_helper.py": "# runner unknown\n",
                     "pkg/local_check.py": "import unittest as u\nif __name__ == '__main__':\n    u.main()\n",
                     **(extra or {})})
    return inspect_repo(WorkTree(tmp_path))


def test_workflow_declares_standalone_runners_and_respects_working_directories(tmp_path):
    payload = _inspect(tmp_path, {"run": "uv run local_check.py"}, {"run": "node --test", "working-directory": "."})
    tests = [c for c in payload["checks"] if c["kind"] == "test"]
    assert [(c["ecosystem"], c["name"], c["directory"]) for c in tests] == [
        ("node", "node --test", "."), ("python", "unittest", "pkg")]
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
    assert "checks.test.runner-unknown" in {f["rule"] for f in payload["findings"]}
