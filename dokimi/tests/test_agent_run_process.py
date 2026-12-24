# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from dokimi import process
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.host_process import UsageProcess
from dokimi.agent_run.runner import Agent, Run
from dokimi.agent_run.scoring import PROCESS_POINTS
from dokimi.artifacts import save_artifact
from dokimi.files import InputError
from dokimi.repos.transcript import Transcript

from tests._agent_run_fixtures import _done, _task
from tests._agent_run_fixtures import _posix_agent_launch as _posix_agent_launch
from tests._agent_run_fixtures import _verified_control_precondition as _verified_control_precondition


def _observed_process():
    return {
        "max_seconds": 240, "max_output_tokens": 8192,
        "docs_file": "guide.md", "docs_url": "https://example.com/guide/",
        "recovery_command": "python audit.py",
    }


@pytest.mark.parametrize("config", [
    None, {}, {"max_seconds": False}, {"max_seconds": float("nan")},
    {"max_seconds": "240"}, {"max_seconds": 0}, {"max_output_tokens": -1}, {"max_output_tokens": 0},
    {"docs_file": 3}, {"docs_url": ""}, {"recovery_command": ""},
])
def test_runner_refuses_invalid_process_configuration(tmp_path, config):
    task = _task(tmp_path / "task")
    task.verifier["usage_process"] = {**_observed_process(), **config} if config else config
    run = Run([task], [Agent("codex", "m")], Route("litellm", None, None), "host", 1, tmp_path / "runs")
    with pytest.raises(InputError, match="verifier.usage_process"):
        run.validate()
    assert not run.output.exists()


@pytest.mark.parametrize("retry_changes", [
    {"denied": True}, {"rc": 1}, {"rc": None}, {"text": "python audit.py something-else"},
])
def test_process_checks_completed_commands_before_awarding_recovery(retry_changes):
    rule = UsageProcess.load("audit", {"usage_process": {
        **_observed_process(), "max_seconds": 1.5, "max_output_tokens": 1,
    }})
    assert rule is not None
    completed = replace(process.Completed(("claude",), 0, b"", b""), elapsed_sec=1)
    failed = {"kind": "command", "text": "python audit.py scratch", "rc": 1}
    trace = Transcript(command_results=[failed, {**failed, "rc": 0, **retry_changes}], is_error=True, output_tokens=1,
                       output_tokens_complete=True)
    row = rule.apply({"verdict": "PASS", "result_points": 50}, completed, trace)
    assert row["process_points"] == {**dict.fromkeys(PROCESS_POINTS, 0), "speed": 10, "efficiency": 10}


@pytest.mark.parametrize(("case", "expected"), [
    ("pass", PROCESS_POINTS),
    ("claude", PROCESS_POINTS),
    ("claude-absolute-read", PROCESS_POINTS),
    ("dot-path", PROCESS_POINTS),
    ("slow", {**PROCESS_POINTS, "speed": 0}),
    ("expensive", {**PROCESS_POINTS, "efficiency": 0}),
    ("missing-usage", {**PROCESS_POINTS, "efficiency": 0}),
    ("partial-usage", {**PROCESS_POINTS, "efficiency": 0}),
    ("unfinished-turn", {**PROCESS_POINTS, "efficiency": 0}),
    ("partial-claude-usage", {**PROCESS_POINTS, "efficiency": 0}),
    ("missing-citation", {**PROCESS_POINTS, "docs": 0}),
    ("failed-read", {**PROCESS_POINTS, "docs": 0}),
    ("unfinished-read", {**PROCESS_POINTS, "docs": 0}),
    ("unfinished-claude-read", {**PROCESS_POINTS, "docs": 0}),
    ("failed-bash-read", {**PROCESS_POINTS, "docs": 0}),
    ("masked-claude-read-error", {**PROCESS_POINTS, "docs": 0}),
    ("masked-codex-read-error", {**PROCESS_POINTS, "docs": 0}),
    ("exact-recovery-command", PROCESS_POINTS),
    ("different-failure-code", PROCESS_POINTS),
    ("wrong-retry", {**PROCESS_POINTS, "recovery": 0}),
    ("no-recovery-policy", {**PROCESS_POINTS, "recovery": 0}),
    ("bad-exit", {**PROCESS_POINTS, "friction": 0, "speed": 0}),
    ("wrong-result", dict.fromkeys(PROCESS_POINTS, 0)),
    ("inconclusive", None),
])
def test_host_usage_scores_observed_process(tmp_path, monkeypatch, case, expected):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    task = _task(tmp_path / "task")
    if case == "claude-absolute-read":
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        alias = tmp_path / "alias"
        try:
            alias.symlink_to(scratch, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"directory symlinks unavailable: {exc}")
        monkeypatch.setattr(tempfile, "tempdir", str(alias))
    config = _observed_process()
    if case == "no-recovery-policy":
        del config["recovery_command"]
    if case == "dot-path":
        config["docs_file"] = "./guide.md"
    if case == "exact-recovery-command":
        config["recovery_command"] = "python audit.py scratch"
    task.verifier["usage_process"] = config

    def command(text, rc):
        return {"type": "item.completed", "item": {"type": "command_execution",
                "command": text, "exit_code": rc, "aggregated_output": "trace output"}}

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            records = []
            read = ("Read", {"file_path": "guide.md"}, False)
            if case == "claude-absolute-read":
                read = ("Read", {"file_path": str(Path(kwargs["cwd"]).resolve() / "guide.md")}, False)
            if case == "failed-bash-read":
                read = ("Bash", {"command": "cat guide.md; false"}, True)
            if case == "masked-claude-read-error":
                read = ("Bash", {"command": "cat guide.md || true"}, False)
            for identifier, tool, args, error in (
                ("read", *read),
                ("fail", "Bash", {"command": "python audit.py scratch"}, True),
                ("retry", "Bash", {"command": "python audit.py scratch"}, False),
            ):
                records.append({"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": identifier, "name": tool, "input": args},
                ]}})
                if identifier != "read" or case != "unfinished-claude-read":
                    records.append({"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": identifier, "content": "output", "is_error": error},
                    ]}})
            result = {"type": "result", "result": config["docs_url"] + "\nDONE", "usage": {"output_tokens": 500}}
            if case == "partial-claude-usage":
                result["modelUsage"] = {"main": {"outputTokens": 500}, "helper": {"inputTokens": 200}}
            records.append(result)
            return replace(_done(argv, *records), elapsed_sec=240)
        if argv[0] == "codex":
            citation = "" if case == "missing-citation" else config["docs_url"]
            retry = "other" if case == "wrong-retry" else "scratch"
            read_command = "cat guide.md || true" if case == "masked-codex-read-error" else "cat guide.md"
            read = command(read_command, int(case == "failed-read"))
            if case == "unfinished-read":
                read = {"type": "item.started", "item": {"type": "command_execution", "command": "cat guide.md"}}
            records = [
                read,
                command("python audit.py scratch", 2 if case == "different-failure-code" else 1),
                command(f"python audit.py {retry}", 0),
                {"type": "item.completed", "item": {"type": "agent_message", "text": f"{citation}\nDONE"}},
            ]
            if case != "missing-usage":
                records.append({"type": "turn.completed", "usage": {
                    "input_tokens": 10, "output_tokens": 8193 if case == "expensive" else 8192,
                }})
            if case == "partial-usage":
                records.append({"type": "turn.completed", "usage": {"input_tokens": 10}})
            if case == "unfinished-turn":
                records.append({"type": "turn.started"})
            return replace(_done(argv, *records, rc=int(case == "bad-exit")),
                           elapsed_sec=241 if case == "slow" else 240)
        if case == "inconclusive":
            return _done(argv, {"verdict": "INCONCLUSIVE"})
        return _done(argv, {"correct": case != "wrong-result", "integrity": True,
                           "no_hallucination": True, "process": dict.fromkeys(PROCESS_POINTS, 0)})

    output = tmp_path / "runs"
    agent = "claude-code" if "claude" in case or case == "failed-bash-read" else "codex"
    run = Run([task], [Agent(agent, "m")], Route("litellm", None, None), "host", 1, output, runner=execute)
    data = save_artifact("agent_run", run.execute(), output / "agent-run.json")
    row, = data["sessions"]
    assert row.get("process_points") == expected
    assert row["agent_wall_s"] == (241 if case == "slow" else 240)
    assert row["points"] == (None if expected is None else row["result_points"] + sum(expected.values()))
