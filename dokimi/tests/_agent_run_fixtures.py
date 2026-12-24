# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json

import pytest

from dokimi import process
from dokimi.harnesses.tasks import TaskSpec


def _done(argv, *records, rc=0, stderr=""):
    stdout = "\n".join(json.dumps(row) for row in records).encode()
    return process.Completed(tuple(map(str, argv)), rc, stdout, stderr.encode())


@pytest.fixture(autouse=True)
def _posix_agent_launch(monkeypatch):
    # The fake runners expect bare `claude` / `codex`; the windows_agent tests switch the Windows lookup back on.
    from dokimi.agent_run import adapters

    monkeypatch.setattr(adapters, "_WINDOWS", False)


@pytest.fixture(autouse=True)
def _verified_control_precondition(monkeypatch):
    from dokimi.agent_run import runner

    def verified(tasks, mode, **kwargs):
        return {"mode": mode, "tasks": [{"task": task.name, "status": "PASS",
                                         "task_digest": runner.task_control_digest(task.path)} for task in tasks]}

    monkeypatch.setattr(runner, "check_controls", verified)


def _task(root):
    root.mkdir(parents=True, exist_ok=True)
    return TaskSpec("first-result", root, "Run a fit", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}", "{workspace}", "{transcript}"]})

