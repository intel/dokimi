# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A task whose ``environment/`` cannot be listed errors its cell with a message that names the directory (#1632).

``TaskSpec.environment_upload`` reads whether ``environment/`` holds files to copy into the started container; a
directory it cannot list is not an empty one, so the property raises ``ValueError`` and the runner records the cell error.
"""

from __future__ import annotations

import errno
import os

import pytest

from dokimi.harnesses import TaskSuiteRunner, load_task
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.task_image import upload_environment
from tests.test_harbor_docker_image import _daemon, _task
from tests.unlistable_dir import unlistable, unsearchable


def _message(env):
    return f"cannot list {env}: {os.strerror(errno.EACCES)}"


def test_the_upload_of_an_environment_dir_that_cannot_be_listed_is_a_value_error_naming_it(tmp_path):
    path = _task(tmp_path)
    spec = load_task(path)
    with unlistable(path / "environment"), pytest.raises(ValueError) as raised:
        _ = spec.environment_upload
    assert str(raised.value) == _message(path / "environment")


def test_upload_environment_raises_that_error_before_any_docker_call(tmp_path):
    path = _task(tmp_path)
    spec = load_task(path)
    calls: list[list[str]] = []
    with unlistable(path / "environment"), pytest.raises(ValueError, match=f"^{_message(path / 'environment')}$"):
        upload_environment(spec, "c", None, lambda argv, log, **kw: calls.append(argv))
    assert calls == []


@pytest.mark.parametrize("guard", [unlistable, unsearchable], ids=["mode-111", "mode-000"])
def test_a_docker_run_records_the_cell_error_before_any_pull_build_or_container(tmp_path, guard):
    path = _task(tmp_path)
    cli = _daemon()
    with guard(path / "environment"):
        row = TaskSuiteRunner(tasks=[load_task(path)], harnesses=["docker-oracle"], output_root=tmp_path / "runs",
                              runner=cli).run()["results"][0]
    assert row["reward"] is None
    assert row["metrics"]["error"] == f"ValueError: {_message(path / 'environment')}"
    assert not [a for a in cli.args if a[0] in ("pull", "build", "run", "rm", "create", "start", "cp")]


@pytest.mark.parametrize("mode", ["docker-null", "docker-probe"])
def test_the_probe_and_null_modes_refuse_an_unlistable_environment_dir_before_docker_too(tmp_path, mode):
    path = _task(tmp_path)
    cli = _daemon()
    with unlistable(path / "environment"):
        row = TaskSuiteRunner(tasks=[load_task(path)], harnesses=[mode], output_root=tmp_path / "runs",
                              runner=cli).run()["results"][0]
    assert row["metrics"]["error"] == f"ValueError: {_message(path / 'environment')}"
    assert not [a for a in cli.args if a[0] in ("pull", "build", "run")]


def test_a_task_with_a_dockerfile_is_built_though_its_environment_dir_cannot_be_listed(tmp_path):
    path = _task(tmp_path, image=None, dockerfile=True)
    cli = _daemon()
    with unlistable(path / "environment"):
        assert load_task(path).environment_upload is None
        TaskSuiteRunner(tasks=[load_task(path)], harnesses=["docker-oracle"], output_root=tmp_path / "runs",
                        runner=cli).run()
    assert [a for a in cli.args if a[0] == "build"]


def test_a_task_with_a_compose_file_only_is_not_uploaded_though_its_environment_dir_cannot_be_listed(tmp_path):
    path = _task(tmp_path, env_files=())
    (path / "environment" / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")
    assert load_task(path).environment_upload is None
    with unlistable(path / "environment"):
        assert load_task(path).environment_upload is None


def test_an_absent_environment_dir_is_not_uploaded_and_not_an_error(tmp_path):
    path = _task(tmp_path, env_files=())
    (path / "environment").rmdir()
    assert load_task(path).environment_upload is None


def test_a_nested_unlistable_subdirectory_is_not_read_by_the_early_check(tmp_path):
    path = _task(tmp_path, env_files=("sub/a.txt",))
    with unlistable(path / "environment" / "sub"):
        assert load_task(path).environment_upload == path / "environment"
        cli = _daemon()
        create_harness("docker-oracle", runner=cli).run(load_task(path), output_dir=tmp_path / "out")
    assert [a for a in cli.args if a[0] == "run"]


def test_an_environment_dir_with_files_is_still_uploaded_and_an_empty_or_absent_one_is_not(tmp_path):
    path = _task(tmp_path)
    assert load_task(path).environment_upload == path / "environment"
    cli = _daemon()
    create_harness("docker-oracle", runner=cli).run(load_task(path), output_dir=tmp_path / "out")
    assert [a for a in cli.args if a[0] == "cp" and a[1] == f"{path / 'environment'}/."]
    empty = _task(tmp_path / "empty", env_files=())
    assert load_task(empty).environment_upload is None
    (empty / "environment").rmdir()
    assert load_task(empty).environment_upload is None
