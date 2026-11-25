# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.runner import Agent, Run
from dokimi.agent_run.scoring import PROCESS_POINTS, usage_summary
from dokimi.artifacts import save_artifact
from dokimi.harnesses.tasks import TaskSpec


def _done(argv, *records, rc=0, stderr=""):
    stdout = "\n".join(json.dumps(row) for row in records).encode()
    return process.Completed(tuple(map(str, argv)), rc, stdout, stderr.encode())


def _task(root):
    return TaskSpec("first-result", root, "Run a fit", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}", "{workspace}", "{transcript}"]})


def test_checker_decides_even_when_both_agents_claim_success(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    monkeypatch.setenv("UNRELATED_AUTH_TOKEN", "unrelated-secret-value")
    workspaces = set()

    def execute(argv, *, cwd, env, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            workspaces.add(cwd)
            assert "LITELLM_KEY" not in env.resolve()
            return _done(argv)
        if argv[0] in {"claude", "codex"}:
            assert cwd in workspaces and "UNRELATED_AUTH_TOKEN" not in env.resolve()
            (cwd / "result.txt").write_text(argv[0], encoding="utf-8")
            if argv[0] == "claude":
                return _done(argv, {"type": "result", "result": "test-route-credential\nDONE",
                                    "num_turns": 2, "total_cost_usd": 0.1,
                                    "usage": {"input_tokens": 4, "cache_read_input_tokens": 3, "output_tokens": 2}})
            return _done(argv, {"type": "item.completed", "item": {"type": "agent_message", "text": "DONE"}},
                         {"type": "turn.completed", "usage": {"input_tokens": 8, "output_tokens": 3}})
        assert "ANTHROPIC_AUTH_TOKEN" not in env.resolve() and "DOKIMI_AGENT_ROUTE_KEY" not in env.resolve()
        assert Path(argv[2]) == cwd and Path(argv[3]).is_file()
        return _done(argv, {"correct": True, "integrity": (cwd / "result.txt").read_text() == "claude",
                           "no_hallucination": True, "process": PROCESS_POINTS})

    output = tmp_path / "runs"
    run = Run([_task(tmp_path / "tasks")], [Agent("claude-code", "m1"), Agent("codex", "m2")],
              Route("litellm", None, "LITELLM_KEY"), "host", 3, output, runner=execute)
    data = save_artifact("agent_run", run.execute(), output / "agent-run.json")
    assert len(workspaces) == 6 and all(not p.exists() for p in workspaces)
    assert [r["verdict"] for r in data["sessions"]] == ["PASS"] * 3 + ["FAIL"] * 3
    assert [r["false_success"] for r in data["sessions"]] == [False] * 3 + [True] * 3
    assert [(r["usage"], r["stable_tasks"]) for r in data["usage"]] == [(10, 1), (8.5, 0)]
    assert data["sessions"][0]["tokens_in"] == 7
    assert data["sessions"][3]["tokens_in"] == 8
    assert "test-route-credential" not in (output / data["sessions"][0]["transcript"]).read_text()


def test_codex_connection_error_is_inconclusive_and_never_scored(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        assert argv[0] == "codex", "checker must not run on an unavailable model route"
        return _done(argv, {"type": "error", "message": "Reconnecting..."},
                     {"type": "turn.failed", "error": {"message": "stream disconnected"}}, rc=1)

    data = Run([_task(tmp_path / "tasks")], [Agent("codex", "m")], Route("litellm", None, "LITELLM_KEY"),
               "host", 1, tmp_path / "runs", runner=execute).execute()
    assert data["sessions"][0]["verdict"] == "INCONCLUSIVE"
    assert data["usage"][0]["coverage"] == 0
    assert data["usage"][0]["usage"] is None
    assert data["usage"][0]["pass_rate_ci95"] == [0, 1]


def test_v15_usage_and_historical_checker_success_weight_tasks_before_groups():
    rows = [{"task": t, "group": g, "agent": "codex", "model": "m", "verdict": v, "points": p, "claimed": True}
            for t, g, v, p in [("fit", "Core", "PASS", 70), ("install", "Install", "FAIL", 60)]]
    assert usage_summary(rows, 1)[0]["usage"] == pytest.approx(6.7)
    assert usage_summary(rows, 1, pilot=True)[0]["usage"] == pytest.approx(7.0)
    assert usage_summary(rows, 3)[0]["usage"] is None
