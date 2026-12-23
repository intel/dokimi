# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A compose memory limit that is not a finite size is refused where the task is loaded (#2243).

``deploy.resources.limits.memory`` of a terminal-bench v1 ``docker-compose.yaml`` is a task author's text:
``float()`` of a number of 400 digits is ``inf`` and ``int(inf)`` raised ``OverflowError`` out of ``load_task``,
which ``tasks run`` does not catch. The refusal is a ``ValueError`` naming the compose file, as for a bad
``max_agent_timeout_sec`` (#2100). The values the file reads as no limit (or 0) keep giving the default.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.files import InputError
from dokimi.harnesses import load_task
from dokimi.harnesses.tbench_v1 import DEFAULT_MEMORY_MB, MEMORY_ENV, _not_finite, default_memory_mb

_COMPOSE = "services:\n  client:\n    build:\n      dockerfile: Dockerfile\n"
_LIMIT = "    deploy:\n      resources:\n        limits:\n          memory: {}\n"
_REFUSED = r"^docker-compose\.yaml deploy\.resources\.limits\.memory must be a finite size, not "


def _task(root: Path, memory: str) -> Path:
    task = root / "tb-task"
    task.mkdir(parents=True)
    (task / "task.yaml").write_text("instruction: |\n  Do it.\n", encoding="utf-8")
    (task / "Dockerfile").write_text("FROM ubuntu:24.04\n", encoding="utf-8")
    (task / "docker-compose.yaml").write_text(_COMPOSE + _LIMIT.format(memory), encoding="utf-8")
    return task


_NINES = "9" * 400
_NOT_FINITE = [
    (f'"{_NINES}g"', "'" + "9" * 37 + "...'"),
    (f'"{_NINES}"', "'" + "9" * 37 + "...'"),
    (f'"{_NINES}.5m"', "'" + "9" * 37 + "...'"),
    (_NINES, "9" * 37 + "..."),
    (".inf", "inf"),
    ("-.inf", "-inf"),
    (".nan", "nan"),
    ("1.0e+400", "inf"),
]


@pytest.mark.parametrize("literal, shown", _NOT_FINITE)
def test_a_memory_limit_that_is_not_a_finite_size_is_refused_naming_the_compose_file(tmp_path, literal, shown):
    task = _task(tmp_path, literal)
    with pytest.raises(ValueError) as exc:
        load_task(task)
    assert str(exc.value) == (f"docker-compose.yaml deploy.resources.limits.memory must be a finite size, "
                              f"not {shown}: {task.resolve()}")


@pytest.mark.parametrize("literal, mb", [
    ('"4G"', 4096), ("4.0G", 4096), ("512m", 512), ("2147483648", 2048), ("2147483648.0", 2048), ("'1GiB'", 1024),
])
def test_a_finite_memory_limit_is_read_in_megabytes(tmp_path, literal, mb):
    assert load_task(_task(tmp_path, literal)).environment["memory_mb"] == mb


@pytest.mark.parametrize("literal", ["0", '"0g"', "-4", '"-4g"', "true", "false", "null", '"nang"', '"infg"', '"junk"', "[1]"])
def test_a_memory_limit_that_is_no_limit_keeps_the_default(tmp_path, literal):
    assert load_task(_task(tmp_path, literal)).environment["memory_mb"] == DEFAULT_MEMORY_MB


@pytest.mark.parametrize("length, shown", [(40, "9" * 40), (41, "9" * 37 + "...")])
def test_the_refusal_shows_a_value_of_up_to_40_characters_whole(length, shown):
    assert _not_finite("9" * length, Path("t")).endswith(f"not '{shown}': t")


@pytest.mark.parametrize("value, ok", [("1", True), ("16384", True), ("0", False), ("8g", False), ("", True), ("-3", False)])
def test_the_default_memory_setting_is_a_positive_number_of_mb(monkeypatch, value, ok):
    monkeypatch.setenv(MEMORY_ENV, value)
    if ok:
        assert default_memory_mb() == (int(value) if value else DEFAULT_MEMORY_MB)
    else:
        with pytest.raises(ValueError, match=MEMORY_ENV):
            default_memory_mb()


def test_tasks_run_refuses_the_task_as_input_error_naming_the_compose_file(tmp_path):
    _task(tmp_path / "root", f'"{_NINES}g"')
    args = build_parser().parse_args(["tasks", "run", "--tasks", "tb-task", "--tasks-root", str(tmp_path / "root"),
                                      "--harness", "docker-oracle", "--dry-run", "--out-dir", str(tmp_path / "out")])
    with pytest.raises(InputError, match=_REFUSED + r"'9{37}\.\.\.': "):
        args.func(args)
