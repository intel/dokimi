# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The interrupted sweep contract in docs/coding-harnesses.md, using the real task CLI."""

import json

import pytest

from dokimi import harnesses
from dokimi.artifacts import validate_artifact
from dokimi.cli import build_parser
from dokimi.process import reply
from docker_cli_fake import DockerCLI
from tests.test_docker_task_md import _harbor


def _sweep(tmp_path, monkeypatch, capsys, message):
    # The oracle has no agent. Only the following Claude solve needs an isolated network.
    from dokimi.harnesses import container_agent

    monkeypatch.setattr(container_agent, "preflight", lambda env: None)
    monkeypatch.setattr(container_agent, "claude_binary", lambda: tmp_path / "claude")
    monkeypatch.setattr("dokimi.harnesses.docker_solver.operator_source_env",
                        lambda: {"ANTHROPIC_API_KEY": "test"})
    root = tmp_path / "tasks"
    for name in ("first", "second"):
        _harbor(root, name)

    def answer(call):
        if call.argv[1:3] == ("network", "create"):
            return reply(stderr=message, returncode=1)
        return None

    daemon = DockerCLI(answer=answer)
    real = harnesses.TaskSuiteRunner
    monkeypatch.setattr(harnesses, "TaskSuiteRunner", lambda **kw: real(runner=daemon, **kw))
    out = tmp_path / "trials"
    args = build_parser().parse_args(["tasks", "run", "--tasks", "first,second", "--tasks-root", str(root),
                                      "--harness", "docker-oracle,docker-claude", "--reps", "2", "--json",
                                      "--out-dir", str(out)])
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    text = capsys.readouterr()
    doc = json.loads(text.out)
    artifact = json.loads((out / "task_runs.json").read_text())
    validate_artifact("task_runs", artifact)
    assert doc["status"] == "failed" and doc["cost"]["calls"] == 0
    assert doc["data"]["results"] == artifact["results"]
    assert not any(daemon.is_solver(call.argv) for call in daemon.calls)
    return artifact, text.err, daemon


@pytest.mark.parametrize("reason", [
    "all predefined address pools have been fully subnetted",
    "could not find an available, non-overlapping IPv4 address pool among the defaults",
])
def test_pool_exhaustion_saves_completed_cells_and_stops_before_provider(tmp_path, monkeypatch, capsys, reason):
    artifact, err, daemon = _sweep(tmp_path, monkeypatch, capsys, f"Error response from daemon: {reason}")
    one, two, failed = artifact["results"]
    assert [row["reward"] for row in (one, two, failed)] == [1.0, 1.0, None]
    assert failed["metrics"]["solver_started"] is False
    assert failed["metrics"]["setup_error_code"] == "docker_address_pool_exhausted"
    assert reason in failed["metrics"]["error"] and "default-address-pools" in err
    assert sum(c[:2] == ["network", "create"] for c in daemon.args) == 1
    assert artifact["unattempted"] == [
        {"task": t, "harness": h, "repeat": r} for t, h, r in [
            ("first", "docker-claude", 2), ("second", "docker-oracle", 1), ("second", "docker-oracle", 2),
            ("second", "docker-claude", 1), ("second", "docker-claude", 2),
        ]
    ]
    assert sum(s["n"] for s in artifact["summary"]["per_harness"].values()) == 3


def test_unrelated_network_failure_continues_the_sweep(tmp_path, monkeypatch, capsys):
    artifact, err, daemon = _sweep(tmp_path, monkeypatch, capsys, "permission denied")
    assert len(artifact["results"]) == 8 and "unattempted" not in artifact
    assert sum(c[:2] == ["network", "create"] for c in daemon.args) == 4
    failed = next(r for r in artifact["results"] if r["harness"] == "docker-claude")
    assert "setup_error_code" not in failed["metrics"] and "default-address-pools" not in err
    assert "docker network failed (exit 1)" in failed["metrics"]["error"]
    assert "permission denied" in (tmp_path / "trials/first/docker-claude/run1/run.log").read_text()


def test_network_timeout_with_truncated_daemon_text_stays_a_timeout():
    from dokimi.harnesses.container_agent import _create_network

    timeout = reply(stderr="all predefined address pools have been fully subnetted", returncode=124,
                    timed_out=True)
    with pytest.raises(RuntimeError, match="timed out after"):
        _create_network(lambda *args, **kwargs: timeout, "test", "n", None)
