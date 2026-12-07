# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#1301: ``repo run`` and the full ``eval check`` apply the required-key rule of ``eval check --schema-only``."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from repo_eval_fixture import make_repo

ROOT = Path(__file__).resolve().parents[1]


def _cli(tmp_path: Path, mutate, check: bool = False):
    dest = tmp_path / "fx"
    dest.mkdir()
    root, _base = make_repo(dest)
    tj = root / ".agent-eval/tasks/fix_add/task.json"
    data = json.loads(tj.read_text())
    if isinstance(mutate, str):
        tj.write_text(mutate)
    else:
        mutate(data)
        tj.write_text(json.dumps(data))
    if check:
        cmd = [sys.executable, "cli.py", "eval", "check", str(root), "--docker", "/bin/true",
               "--task", "fix_add", "--out-dir", str(tmp_path / "chk")]
    else:
        cmd = [sys.executable, "cli.py", "repo", "run", str(root), "--arm", "guidance:none", "--model", "m",
               "--name", "n", "--out-dir", str(tmp_path / "run"), "--task", "fix_add", "--bin", "/bin/true",
               "--docker", "/bin/true", "--agent-network", "bridge"]
    run = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    return run, run.stdout + run.stderr


def _refused(run, out, key):
    assert "Traceback" not in out, out
    assert "1 ran" not in out, out
    assert run.returncode == 1, out
    assert key in out


@pytest.mark.parametrize("check", [False, True], ids=["run", "check"])
def test_task_without_base_is_refused(tmp_path, check):
    """#1301: a task.json without `base` is refused in `repo run` and `eval check`, as `--schema-only` does."""
    run, out = _cli(tmp_path, lambda d: d.pop("base"), check)
    _refused(run, out, "'base'")


def test_run_task_without_prompt_is_refused(tmp_path):
    """#1301: a task.json without `prompt` is refused before a cell starts."""
    run, out = _cli(tmp_path, lambda d: d.pop("prompt"))
    _refused(run, out, "'prompt'")


def test_run_task_without_id_is_refused(tmp_path):
    """#1301: a task.json without `id` is refused, not run."""
    run, out = _cli(tmp_path, lambda d: d.pop("id"))
    _refused(run, out, "'id'")


def test_run_task_numeric_prompt_is_refused(tmp_path):
    """#1301: a numeric `prompt` is refused, not run."""
    run, out = _cli(tmp_path, lambda d: d.__setitem__("prompt", 5))
    _refused(run, out, "'prompt'")


def test_run_task_empty_prompt_is_refused(tmp_path):
    """#1301: a blank `prompt` is refused, not run."""
    run, out = _cli(tmp_path, lambda d: d.__setitem__("prompt", "  "))
    _refused(run, out, "'prompt'")


def test_run_task_id_differing_from_directory_is_refused(tmp_path):
    """#1301: an `id` that differs from the directory name is refused, as `--schema-only` does."""
    run, out = _cli(tmp_path, lambda d: d.__setitem__("id", "other"))
    _refused(run, out, "does not equal the directory name")


def test_run_task_json_not_an_object_is_refused(tmp_path):
    """#1301: a task.json that is not a JSON object is refused with a message, not a traceback."""
    run, out = _cli(tmp_path, "[]")
    _refused(run, out, "must be a JSON object")


def test_task_key_problems_rule():
    """#1301: a non-string or blank key and an id that differs from the directory are each reported."""
    from dokimi.repos.manifest import TASK_REQUIRED, task_key_problems

    ok = {k: "v" for k in TASK_REQUIRED} | {"id": "t"}
    assert task_key_problems(ok, "t") == []
    assert task_key_problems({**ok, "base": 5}, "t") == ["missing or empty required key 'base'"]
    assert task_key_problems({**ok, "base": " "}, "t") == ["missing or empty required key 'base'"]
    assert task_key_problems({**ok, "id": "x"}, "t") == ["id 'x' does not equal the directory name 't'"]
    assert task_key_problems({k: v for k, v in ok.items() if k != "id"}, "t") == ["missing or empty required key 'id'"]


def _tasks_dir(tmp_path, body):
    from types import SimpleNamespace

    d = tmp_path / "tasks" / "t"
    d.mkdir(parents=True)
    (d / "task.json").write_text(body)
    manifest = SimpleNamespace(tasks="ev/tasks", run_paths=lambda: ("ev", "ev/tasks"))
    return tmp_path, manifest


@pytest.mark.parametrize("body", ["[]", '{"id": "t"}'], ids=["not-object", "missing-keys"])
def test_load_tasks_refuses_bad_task_unless_keys_unchecked(tmp_path, body):
    """#1301: `load_tasks` refuses a bad task.json, and `check_keys=False` (the grader scan) reads it as is."""
    from dokimi.repos.workspace import PrepError, load_tasks

    content, manifest = _tasks_dir(tmp_path, body)
    with pytest.raises(PrepError, match="task.json"):
        load_tasks(content, manifest)
    assert [t.id for t in load_tasks(content, manifest, check_keys=False)] == ["t"]


def test_load_tasks_names_a_tasks_directory_it_cannot_list_and_keeps_no_task_for_a_missing_one(tmp_path):
    """#1507: a tasks directory at mode 111 is a PrepError naming it, not `no task under ...`; a missing one has none."""
    from dokimi.repos.workspace import PrepError, load_tasks
    from tests.unlistable_dir import unlistable

    content, manifest = _tasks_dir(tmp_path, "{}")
    assert [t.id for t in load_tasks(content, manifest, check_keys=False)] == ["t"]
    with unlistable(tmp_path / "tasks"), pytest.raises(PrepError) as err:
        load_tasks(content, manifest, check_keys=False)
    assert f"cannot list {tmp_path / 'tasks'}: Permission denied" in str(err.value) and "no task under" not in str(err.value)
    with pytest.raises(PrepError, match=r"no task under ev/tasks \(no \*/task.json\)"):
        load_tasks(tmp_path / "elsewhere", manifest)
