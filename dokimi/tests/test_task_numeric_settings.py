# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A task's memory and timeout settings are finite numbers of 0 or more, or ``load_task`` refuses the task (#2100, #2101).

``docs/coding-harnesses.md`` ("fails discovery of the whole root, as a malformed ``task.toml`` does") and
``docs/contributing-terminal-bench-task.md`` (``load_task()`` raises) give the task loader the refusal; a ``ValueError``
out of it is ``InputError`` (exit 2) from ``tasks run``. The docker solver and the Harbor export then see a finite value.
"""

from __future__ import annotations

import io
import tomllib
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.files import InputError
from dokimi.harnesses import load_task
from dokimi.harnesses.docker_solver import DockerSolverHarness
from dokimi.harnesses.harbor_export import _task_toml
from dokimi.harnesses.tasks import _task_build_timeout, _task_verify_timeout
from docker_cli_fake import DockerCLI

_FIELDS = [("environment", "memory_mb"), ("agent", "timeout_sec"), ("verifier", "timeout_sec"),
           ("environment", "build_timeout_sec")]
_NORMAL = {"environment": {"memory_mb": "512", "build_timeout_sec": "300"}, "agent": {"timeout_sec": "60"},
           "verifier": {"timeout_sec": "30"}}
_NOT_SETTINGS = ["inf", "-inf", "nan", "-5", "-0.5", "1e400", '"abc"', '"30"', "true", "false", "[1]"]


def _harbor(tmp_path: Path, table: str | None = None, key: str | None = None, literal: str = "") -> Path:
    """A Harbor task whose ``[table] key`` is the TOML ``literal`` and whose other settings are normal."""
    task = tmp_path / "bad-settings"
    (task / "tests").mkdir(parents=True)
    (task / "environment").mkdir()
    (task / "instruction.md").write_text("x", encoding="utf-8")
    lines = ["[metadata]", "tags = []"]
    for name, values in _NORMAL.items():
        lines.append(f"[{name}]")
        lines += [f"{k} = {literal if (name, k) == (table, key) else v}" for k, v in values.items()]
    (task / "task.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return task


@pytest.mark.parametrize("literal", _NOT_SETTINGS)
@pytest.mark.parametrize("table, key", _FIELDS)
def test_a_setting_that_is_not_a_finite_number_of_0_or_more_is_refused_with_the_file_and_path(tmp_path, table, key, literal):
    task = _harbor(tmp_path, table, key, literal)
    value = tomllib.loads(f"x = {literal}")["x"]
    expected = (f"task.toml [{table}] {key} must be a finite number of 0 or more, not {value!r}: {task.resolve()}")
    with pytest.raises(ValueError) as exc:
        load_task(task)
    assert str(exc.value) == expected


@pytest.mark.parametrize("table, key", _FIELDS)
def test_zero_and_a_normal_setting_load_as_before(tmp_path, table, key):
    assert load_task(_harbor(tmp_path)).timeout_sec == 60.0
    zero = load_task(_harbor(tmp_path / "zero", table, key, "0"))
    assert zero.environment["memory_mb"] == (0 if key == "memory_mb" else 512)
    assert zero.agent["timeout_sec"] == (0 if (table, key) == ("agent", "timeout_sec") else 60)


def test_zero_timeouts_and_a_zero_memory_reach_the_consumers_unchanged(tmp_path):
    zero_build = load_task(_harbor(tmp_path / "a", "environment", "build_timeout_sec", "0"))
    assert _task_build_timeout(zero_build) == 0.0
    zero_verify = load_task(_harbor(tmp_path / "b", "verifier", "timeout_sec", "0"))
    assert _task_verify_timeout(zero_verify) == 0.0
    assert "[verifier]\ntimeout_sec = 0.0\n" in _task_toml(zero_verify)
    assert "[environment]" not in _task_toml(load_task(_harbor(tmp_path / "c", "environment", "memory_mb", "0")))


def test_a_finite_float_memory_is_read_by_both_consumers_as_whole_megabytes(tmp_path):
    task = load_task(_harbor(tmp_path, "environment", "memory_mb", "512.9"))
    cli = DockerCLI()
    DockerSolverHarness(harness_id="docker-oracle", mode="oracle", runner=cli)._start_container(
        task, "img:latest", "c", io.StringIO())
    run_call = next(c for c in cli.args if c[0] == "run")
    assert run_call[run_call.index("--memory") + 1] == "512m"
    assert "memory_mb = 512\n" in _task_toml(task)


_TASK_MD = "---\nschema_version: '1.3'\n{tables}---\nDo it.\n"
_TASK_YAML = "instruction: |\n  Do it.\n{extra}"


@pytest.mark.parametrize("name, literal", [("sandbox", ".inf"), ("sandbox", "-3"), ("sandbox", "'512'"), ("environment", ".nan")])
def test_a_task_md_names_the_table_it_was_written_in(tmp_path, name, literal):
    task = tmp_path / "md-task"
    task.mkdir()
    (task / "task.md").write_text(_TASK_MD.format(tables=f"{name}:\n  memory_mb: {literal}\n"), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"^task\.md \[{name}\] memory_mb must be a finite number of 0 or more, not .*: "):
        load_task(task)


@pytest.mark.parametrize("table", ["agent", "verifier"])
def test_a_task_md_names_the_agent_or_verifier_table_beside_a_sandbox_table(tmp_path, table):
    task = tmp_path / "md-task"
    task.mkdir()
    (task / "task.md").write_text(_TASK_MD.format(tables=f"sandbox:\n  memory_mb: 512\n{table}:\n  timeout_sec: -1\n"), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"^task\.md \[{table}\] timeout_sec must be a finite number of 0 or more, not -1: "):
        load_task(task)


@pytest.mark.parametrize("table, key, yaml_key", [("agent", "timeout_sec", "max_agent_timeout_sec"),
                                                  ("verifier", "timeout_sec", "max_test_timeout_sec")])
@pytest.mark.parametrize("literal, shown", [(".inf", "inf"), ("-.inf", "-inf"), (".nan", "nan"), ("-5", "-5.0")])
def test_a_terminal_bench_task_yaml_names_the_key_it_read_the_timeout_from(tmp_path, table, key, yaml_key, literal, shown):
    task = tmp_path / "tb-task"
    task.mkdir()
    (task / "Dockerfile").write_text("FROM ubuntu:24.04\n", encoding="utf-8")
    (task / "task.yaml").write_text(_TASK_YAML.format(extra=f"{yaml_key}: {literal}\n"), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_task(task)
    assert str(exc.value) == f"task.yaml {yaml_key} must be a finite number of 0 or more, not {float(shown)!r}: {task.resolve()}"


@pytest.mark.parametrize("yaml_key", ["max_agent_timeout_sec", "max_test_timeout_sec"])
@pytest.mark.parametrize("literal, shown", [("true", "True"), ("false", "False"), ("'30'", "'30'"), ("abc", "'abc'"), ("[1]", "[1]")])
def test_a_terminal_bench_timeout_that_is_not_a_number_is_refused_as_written(tmp_path, yaml_key, literal, shown):
    task = tmp_path / "tb-task"
    task.mkdir()
    (task / "Dockerfile").write_text("FROM ubuntu:24.04\n", encoding="utf-8")
    (task / "task.yaml").write_text(_TASK_YAML.format(extra=f"{yaml_key}: {literal}\n"), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_task(task)
    assert str(exc.value) == f"task.yaml {yaml_key} must be a finite number of 0 or more, not {shown}: {task.resolve()}"


def test_a_terminal_bench_task_keeps_its_own_memory_and_timeouts(tmp_path):
    task = tmp_path / "tb-task"
    task.mkdir()
    (task / "Dockerfile").write_text("FROM ubuntu:24.04\n", encoding="utf-8")
    (task / "task.yaml").write_text(_TASK_YAML.format(extra="max_agent_timeout_sec: 900\nmax_test_timeout_sec: 120\n"), encoding="utf-8")
    spec = load_task(task)
    assert (spec.timeout_sec, spec.verifier["timeout_sec"], spec.environment["memory_mb"] > 0) == (900.0, 120.0, True)


def test_tasks_run_refuses_a_task_with_an_unusable_setting_as_input_error(tmp_path):
    _harbor(tmp_path / "root", "environment", "memory_mb", "inf")
    args = build_parser().parse_args(["tasks", "run", "--tasks", "bad-settings", "--tasks-root", str(tmp_path / "root"),
                                      "--harness", "docker-oracle", "--dry-run", "--out-dir", str(tmp_path / "out")])
    with pytest.raises(InputError, match=r"task\.toml \[environment\] memory_mb must be a finite number of 0 or more, not inf: "):
        args.func(args)
