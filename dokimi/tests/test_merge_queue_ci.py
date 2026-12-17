# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The merge queue runs a PR's legs again on the tip main will have (docs/releasing.md): the workflows that give the
required checks listen to it, take the legs of a PR there, and run the release readiness step against its base."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _matrix():
    spec = importlib.util.spec_from_file_location("ci_matrix", ROOT / "ci" / "matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_matrix"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["ci.yml", "intel-ci.yml"])
def test_the_workflows_of_the_required_checks_run_in_the_merge_queue(name):
    on = _workflow(name)[True]  # PyYAML reads the bare key `on` as True
    assert on["merge_group"] == {"types": ["checks_requested"]}


def test_a_merge_queue_run_takes_the_python_legs_of_a_pull_request():
    excludes = _workflow("ci.yml")["jobs"]["test"]["strategy"]["matrix"]["exclude"]
    assert len(excludes) == 3
    assert all('["pull_request", "merge_group"]' in leg["python-version"] for leg in excludes)
    matrix = _matrix()
    pythons = [matrix.Python(v, v) for v in ("3.11", "3.13", "3.14", "3.14t")]
    assert [p.version for p in matrix.for_event(pythons, "merge_group")] == ["3.14"]
    assert matrix.for_event(pythons, "merge_group") == matrix.for_event(pythons, "pull_request")


def test_the_release_readiness_step_runs_in_the_merge_queue_against_main():
    step = next(s for s in _workflow("ci.yml")["jobs"]["static"]["steps"] if s.get("name") == "Release readiness (release PRs)")
    assert "github.event_name == 'merge_group'" in step["if"]
    assert "github.event.merge_group.base_ref" in step["env"]["BASE_REF"]
    # The queue gives the base as refs/heads/main; the step reads origin/main.
    first = step["run"].splitlines()[0]
    for given in ("refs/heads/main", "main"):  # the queue's base, then a PR's
        out = subprocess.run(["bash", "-c", f'{first}; echo "$BASE_REF"'], env={"BASE_REF": given},
                             capture_output=True, text=True, check=True).stdout.strip()
        assert out == "main"
