# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.agent_run import adapters, runner
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.runner import Agent, Run
from dokimi.agent_run.scoring import PROCESS_POINTS
from dokimi.files import InputError
from dokimi.harnesses.tasks import TaskSpec


_NS_DENIAL = b"bwrap: Creating new namespace failed: Permission denied\n"


@pytest.mark.parametrize(("failed_edit", "probe_rc", "probe_stderr", "correct", "expected", "probed"), [
    (True, 1, _NS_DENIAL, False, "INCONCLUSIVE", True),
    (True, 0, b"", False, "FAIL", True),
    (True, 2, b"unrecognized subcommand 'sandbox'\n", False, "FAIL", True),
    (True, 0, _NS_DENIAL, False, "FAIL", True),
    (False, 1, _NS_DENIAL, False, "FAIL", False),
    (True, 1, _NS_DENIAL, True, "PASS", False),
])
def test_codex_needs_an_independent_sandbox_failure_before_omitting_a_score(
    tmp_path, monkeypatch, failed_edit, probe_rc, probe_stderr, correct, expected, probed,
):
    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setattr(runner.sys, "platform", "linux")
    executable = str(tmp_path / "bin" / "codex")
    monkeypatch.setattr(runner.shutil, "which", lambda _: executable)
    monkeypatch.setenv("LITELLM_KEY", "test-route-value")
    root = tmp_path / "task"
    root.mkdir()
    task = TaskSpec("fit", root, "Record the result.", {"usage_group": "Core", "source": "synthetic"},
                    {"host_command": ["{python}", "{task_path}/check.py"]})
    controls = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": runner.task_control_digest(root)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: controls)
    probes = []

    def run(argv, *, cwd, env, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return process.Completed(tuple(argv), 0)
        if argv[0] == "codex":
            messages = [
                {"type": "item.completed", "item": {"type": "file_change", "status": "failed" if failed_edit else "completed",
                                                  "changes": [{"path": "result.txt", "kind": "add"}]}},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "The sandbox failed.\nDONE"}},
                {"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}},
            ]
            return process.Completed(tuple(argv), 0, "\n".join(map(json.dumps, messages)).encode())
        if argv[0] == executable:
            assert argv[1:] == ["sandbox", "linux", "--", "/bin/true"]
            assert Path(cwd, "workspace").is_dir()
            assert "DOKIMI_AGENT_ROUTE_KEY" not in env.resolve()
            probes.append(argv)
            return process.Completed(tuple(argv), probe_rc, stderr_bytes=probe_stderr)
        check = {"correct": correct, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS}
        return process.Completed(tuple(argv), 0, json.dumps(check).encode())

    result = Run([task], [Agent("codex", "m")], Route("litellm", None, None),
                 "host", 1, tmp_path / "run", runner=run).execute()
    [row] = result["sessions"]
    assert (row["verdict"], row["tokens_in"], bool(probes)) == (expected, 5, probed)
    assert row["false_success"] is (expected == "FAIL")
    assert (row["points"] is None) == (expected == "INCONCLUSIVE")



def test_agent_run_rejects_non_string_component_before_launch(tmp_path, monkeypatch):
    root = tmp_path / "task"
    root.mkdir()
    task = TaskSpec("fit", root, "Record the result.", {"usage_group": "Core", "component": 2},
                    {"host_command": ["{python}", "{task_path}/check.py"]})
    output = tmp_path / "run"

    def unexpected_process(*args, **kwargs):
        pytest.fail("Invalid task reached process execution")

    monkeypatch.setattr(runner, "check_controls", unexpected_process)
    run = Run([task], [Agent("codex", "m")], Route("litellm", None, None),
              "host", 3, output, runner=unexpected_process)
    with pytest.raises(InputError, match=r"fit: metadata\.component must be a string"):
        run.execute()
    assert not output.exists()
