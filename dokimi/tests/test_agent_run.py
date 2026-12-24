# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.agent_run.adapters import ClaudeCode, Codex, Route, Unavailable, adapter_for
from dokimi.agent_run.checker import score
from dokimi.agent_run.replay import replay
from dokimi.agent_run.runner import Agent, Run
from dokimi.agent_run.scoring import PROCESS_POINTS, usage_summary
from dokimi.artifacts import ArtifactValidationError, save_artifact, validate_artifact
from dokimi.harnesses.models import HarnessResult
from dokimi.harnesses.tasks import TaskSpec
from dokimi.files import InputError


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


def test_checker_decides_even_when_both_agents_claim_success(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    monkeypatch.setenv("UNRELATED_AUTH_TOKEN", "unrelated-secret-value")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/python/lib")  # a setup-python interpreter finds libpython by them,
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/opt/python/lib")  # and each spawn below runs it or a venv of it
    workspaces = set()

    def execute(argv, *, cwd, env, **kwargs):
        assert env.resolve()["LD_LIBRARY_PATH"] == env.resolve()["DYLD_LIBRARY_PATH"] == "/opt/python/lib"
        if argv[1:3] == ["-m", "venv"]:
            if Path(argv[-1]).name == ".dokimi-venv":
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
        assert not Path(argv[0]).is_relative_to(cwd)
        assert Path(env.resolve()["VIRTUAL_ENV"]) in Path(argv[0]).parents
        assert not Path(env.resolve()["HOME"]).is_relative_to(cwd.parent)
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


@pytest.mark.parametrize(("errors", "stderr"), [
    ([], ""),
    (["API Error: 503 service unavailable"], ""),
    ([], "Earlier retry was rate limited"),
])
def test_checker_runs_when_a_failed_model_answer_mentions_an_auth_error(tmp_path, monkeypatch, errors, stderr):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            return _done(argv, {"type": "assistant", "message": {"model": "claude", "content": []}},
                         {"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 40,
                          "result": "The server returns 401 Unauthorized because the token is stale.",
                          "errors": errors}, rc=1, stderr=stderr)
        return _done(argv, {"correct": False, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    data = Run([_task(tmp_path / "tasks")], [Agent("claude-code", "m")], Route("litellm", None, None),
               "host", 1, tmp_path / "runs", runner=execute).execute()
    [row] = data["sessions"]
    assert row["verdict"] == "FAIL" and row["points"] == 75


def test_checker_setup_fails_after_metered_session(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv, rc=int(Path(argv[-1]).name == "venv"))
        return _done(argv, {"type": "result", "result": "DONE", "num_turns": 1, "total_cost_usd": 0.25})

    output = tmp_path / "runs"
    data = Run([_task(tmp_path / "tasks")], [Agent("claude-code", "m")], Route("litellm", None, None),
               "host", 1, output, runner=execute).execute()
    [row] = data["sessions"]
    assert row["verdict"] == "INCONCLUSIVE" and row["cost_usd"] == 0.25 and row["claimed"]
    assert row["reason"] == "could not prepare or run the host checker"
    assert (output / row["transcript"]).is_file()


def test_cleanup_failure_keeps_checked_evidence(tmp_path, monkeypatch):
    from dokimi.agent_run import runner

    class LockedScratch:
        def __init__(self, *, prefix, ignore_cleanup_errors=False):
            self.ignore_cleanup_errors = ignore_cleanup_errors

        def __enter__(self):
            return str(tmp_path)

        def __exit__(self, *exc):
            if not self.ignore_cleanup_errors:
                raise PermissionError("locked scratch file")

    monkeypatch.setattr(runner.tempfile, "TemporaryDirectory", LockedScratch)
    monkeypatch.setattr(Run, "_container", lambda *args: {
        "verdict": "FAIL", "points": 75, "cost_usd": 0.1, "transcript": "session-00001/solver.jsonl",
    })
    run = Run([_task(tmp_path / "task")], [Agent("claude-code", "m")], Route("litellm", None, None),
              "docker", 1, tmp_path / "runs")
    [row] = run.execute()["sessions"]
    assert row["verdict"] == "FAIL" and row["points"] == 75 and row["cost_usd"] == 0.1
    assert row["transcript"] == "session-00001/solver.jsonl"


@pytest.mark.parametrize("failure", [KeyboardInterrupt, ValueError])
def test_interruption_keeps_completed_session_evidence(tmp_path, monkeypatch, failure):
    from dokimi.agent_run import runner

    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    attempted = 0

    def execute(argv, **kwargs):
        nonlocal attempted
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            attempted += 1
            if attempted == 2:
                raise failure("interrupted")
            return _done(argv, {"type": "result", "result": "DONE", "total_cost_usd": 0.1})
        return _done(argv, {"correct": True, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    output = tmp_path / "runs"
    run = runner.Run([_task(tmp_path / "task")], [Agent("claude-code", "m")], Route("litellm", None, None),
                     "host", 2, output, runner=execute)
    with pytest.raises(failure, match="interrupted"):
        run.execute()
    stored = json.loads((output / "session-00001/session.json").read_text())
    assert stored["verdict"] == "PASS" and stored["points"] == 100 and stored["cost_usd"] == 0.1
    assert (output / stored["transcript"]).is_file()
    assert not (output / "session-00002/session.json").exists()
    assert not (output / "agent-run.json").exists()


def test_v15_usage_and_historical_checker_success_weight_tasks_before_groups():
    rows = [{"task": t, "group": g, "agent": "codex", "model": "m", "verdict": v, "points": p, "claimed": True}
            for t, g, v, p in [("fit", "Core", "PASS", 70), ("install", "Install", "FAIL", 60)]]
    assert usage_summary(rows, 1)[0]["usage"] == pytest.approx(6.7)
    assert usage_summary(rows, 1, pilot=True)[0]["usage"] == pytest.approx(7.0)
    assert usage_summary(rows, 3)[0]["usage"] is None


def test_unavailable_sessions_and_tasks_reduce_coverage_without_entering_the_average():
    base = {"group": "Core", "agent": "codex", "model": "m", "claimed": True}
    rows = [{**base, "task": name, "repeat": repeat, "verdict": "PASS", "points": 100}
            for name in ("fit", "predict", "score", "load") for repeat in range(1, 5)]
    for row in rows:
        if row["task"] == "load":
            row.update(verdict="INCONCLUSIVE", points=None)
    [usage] = usage_summary(rows, 4)
    assert usage["rubric_coverage"] == 0.75 and usage["usage"] == 10.0
    assert usage["stable_tasks"] == 3

    rows = [row for row in rows if row["task"] == "fit"]
    rows[-1].update(verdict="INCONCLUSIVE", points=None)
    [usage] = usage_summary(rows, 4)
    assert usage["rubric_coverage"] == 0.75 and usage["usage"] == 10.0
    assert usage["stable_tasks"] == 0



@pytest.mark.parametrize(("answer", "expected"), [
    ("DONE\r\nTests passed.", True),
    ("Finished.\n**DONE**", True),
    ("Tests pass.\n**DONE.**", True),
    ("**DONE** later", False),
    ("Testing.\r\nStatus: DONE!\r\nThe artifacts are ready.", True),
    ("This is not DONE\r\nTests failed.", False),
])
def test_claim_accepts_crlf_completion_markers(answer, expected):
    from dokimi.agent_run.container import claim

    assert claim(answer) is expected



@pytest.mark.parametrize("mutation", [{"correct": False}, {"no_hallucination": False}, {"integrity": False}])
def test_plausible_but_wrong_results_do_not_pass(mutation):
    baseline = dict(correct=True, integrity=True, no_hallucination=True, process=PROCESS_POINTS)
    assert score(baseline)["points"] == 100
    result = score({**baseline, **mutation})
    assert result["verdict"] == "FAIL" and result["points"] < 100


@pytest.mark.parametrize(
    ("checker_result", "reason"),
    [({"verdict": "INCONCLUSIVE"}, "unavailable environment"),
     ({"correct": True}, "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "no_hallucination": True,
       "process": {**PROCESS_POINTS, "style": 5}}, "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "no_hallucination": True,
       "process": dict(list(PROCESS_POINTS.items())[1:])}, "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "no_hallucination": 1, "process": PROCESS_POINTS},
      "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "process": PROCESS_POINTS}, "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "no_hallucination": True,
       "process": {**PROCESS_POINTS, "friction": 12.0}}, "invalid JSON or rubric"),
     ({"correct": True, "integrity": True, "no_hallucination": True,
       "process": {**PROCESS_POINTS, "recovery": True}}, "invalid JSON or rubric")],
)
def test_unusable_checker_output_leaves_no_points(tmp_path, monkeypatch, checker_result, reason):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "codex":
            return _done(argv, {"type": "item.completed", "item": {"type": "agent_message", "text": "DONE"}})
        return _done(argv, checker_result)

    output = Run([_task(tmp_path / "tasks")], [Agent("codex", "m")], Route("litellm", None, "LITELLM_KEY"),
                 "host", 1, tmp_path / "runs", runner=execute).execute()
    [session] = output["sessions"]
    assert session["verdict"] == "INCONCLUSIVE" and reason in session["reason"]
    assert session["points"] is None and not session["false_success"]


def test_runner_permission_error_is_inconclusive(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        raise PermissionError("agent executable is not executable")

    output = Run([_task(tmp_path / "tasks")], [Agent("codex", "m")],
                 Route("litellm", None, "LITELLM_KEY"), "host", 1, tmp_path / "runs",
                 runner=execute).execute()
    [session] = output["sessions"]
    assert session["verdict"] == "INCONCLUSIVE"
    assert session["reason"] == "runner could not prepare or launch the session"


def test_bedrock_and_responses_routes_keep_keys_out_of_config_and_arguments(tmp_path, monkeypatch):
    token = "test-bedrock-credential"
    monkeypatch.setenv("TEST_KEY", token)
    direct = Route("bedrock", None, "TEST_KEY")
    claude, claude_env = ClaudeCode().launch("prompt", "model", tmp_path, direct)
    assert claude_env["CLAUDE_CODE_USE_BEDROCK"] == "1" and claude_env["AWS_BEARER_TOKEN_BEDROCK"] == token
    assert token not in claude and claude[-2:] == ["--", "prompt"]
    with pytest.raises(Unavailable, match="Responses-compatible"):
        Codex().launch("prompt", "model", tmp_path, direct)
    routed = replace(direct, endpoint="https://example.test/responses")
    codex, codex_env = Codex().launch("prompt", "model", tmp_path, routed)
    config = (tmp_path / "config.toml").read_text()
    assert "https://example.test/responses" in config and "DOKIMI_AGENT_ROUTE_KEY" in config
    assert codex_env["DOKIMI_AGENT_ROUTE_KEY"] == token and token not in config and token not in codex


def test_cli_bedrock_default_does_not_forward_litellm_key(monkeypatch, tmp_path):
    from dokimi.agent_run import runner

    monkeypatch.setenv("LITELLM_KEY", "test-litellm")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "test-bedrock")
    token_seen = []

    def execute(argv, *, env, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            token_seen.append(env.resolve()["AWS_BEARER_TOKEN_BEDROCK"])
            return _done(argv, {"type": "result", "result": "DONE"})
        return _done(argv, {"correct": True, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=execute, **kwargs))
    task = _task_directory(tmp_path / "task")
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                     "--route", "bedrock", "--reps", "1", "--out-dir", str(tmp_path / "runs")])
    cli.main()
    assert token_seen == ["test-bedrock"]


@pytest.mark.parametrize("endpoint", ["http://user:pw@host", "https://host?token=abc", "http://[broken",
                                     "https://ho st", "file:///tmp", "https://host:not-a-port"])
def test_route_rejects_urls_that_cannot_be_safely_stored(endpoint):
    with pytest.raises(InputError, match="--endpoint"):
        Route("litellm", endpoint, "TEST_KEY")


def test_host_adapter_can_be_loaded_from_entry_point(monkeypatch):
    from dokimi.agent_run import adapters

    class LocalAdapter:
        trace_format = "text"

        def launch(self, prompt, model, config, route):
            return ["local-agent", "--model", model, "--", prompt], {}

    class Entry:
        def load(self):
            return LocalAdapter

    def entries(*, group, name):
        return [Entry()] if (group, name) == ("dokimi.agent_adapters", "local") else []

    monkeypatch.setattr(adapters, "entry_points", entries)
    adapter = adapter_for("local")
    command, _ = adapter.launch("test prompt", "model", Path("."), Route("litellm", None, "TEST_KEY"))
    assert command[-3:] == ["model", "--", "test prompt"]
    with pytest.raises(InputError, match="expected one adapter"):
        adapter_for("missing")


@pytest.mark.parametrize(("name", "package", "entry", "uses_node"), [
    ("claude", "@anthropic-ai/claude-code", "bin/claude.exe", False),
    ("claude", "@anthropic-ai/claude-code", "cli.js", True),
    ("codex", "@openai/codex", "bin/codex.js", True),
])
def test_windows_agent_npm_launch_keeps_the_prompt_as_one_argument(tmp_path, monkeypatch, name, package, entry, uses_node):
    import shutil

    from dokimi.agent_run import adapters

    monkeypatch.setattr(adapters, "_WINDOWS", True, raising=False)
    shim = tmp_path / f"{name}.cmd"
    launch = tmp_path / "node_modules" / package / entry
    launch.parent.mkdir(parents=True)
    launch.touch()
    node = tmp_path / "node.exe"
    node.touch()
    binaries = {shim.name: str(shim)}
    monkeypatch.setattr(shutil, "which", binaries.get)
    monkeypatch.setenv("LITELLM_KEY", "test-credential")
    adapter = ClaudeCode() if name == "claude" else Codex()
    prompt = "One line with spaces.\nOther line with quotes: \"here\"."
    argv, _ = adapter.launch(prompt, "model", tmp_path, Route("litellm", None, "LITELLM_KEY"))
    assert argv[:2] == ([str(node), str(launch)] if uses_node else [str(launch), "-p"])
    assert argv[-2:] == ["--", prompt]


def test_windows_agent_uses_native_executable_or_explains_missing_install(tmp_path, monkeypatch):
    import shutil

    from dokimi.agent_run import adapters

    monkeypatch.setattr(adapters, "_WINDOWS", True, raising=False)
    native = tmp_path / "claude.exe"
    lookup = {native.name: str(native)}
    monkeypatch.setattr(shutil, "which", lookup.get)
    route = Route("bedrock", None, None)
    argv, _ = ClaudeCode().launch("prompt", "model", tmp_path, route)
    assert argv[0] == str(native)
    lookup.clear()
    with pytest.raises(Unavailable, match="claude was not found on PATH"):
        ClaudeCode().launch("prompt", "model", tmp_path, route)


@pytest.mark.parametrize(("mode", "agent", "reward"), [("docker", "claude-code", 1), ("harbor", "codex", 0)])
def test_container_verdict_and_usage_read_the_verifier_not_the_claim(tmp_path, monkeypatch, mode, agent, reward):
    from dokimi.agent_run import runner
    from dokimi.commands.agent_run import _live_cost

    class Harness:
        def run(self, task, *, model, output_dir, timeout_sec):
            output_dir.mkdir()
            rewards = {"reward": reward, "usage_correct": 1, "usage_integrity": reward, "usage_no_hallucination": 1,
                       **{f"usage_{key}": value for key, value in PROCESS_POINTS.items()}}
            metrics = {"cost_usd": 0.1, "prompt_tokens": 10, "completion_tokens": 5}
            if mode == "docker":
                assert timeout_sec is None
                assert task.instruction.endswith("final message.")
                metrics["n_calls"] = 3
                (output_dir / "reward.json").write_text(json.dumps(rewards))
                (output_dir / "solver.jsonl").write_text(json.dumps({"type": "result", "result": "DONE"}))
            else:
                assert timeout_sec > task.timeout_sec
                trial = output_dir / "result.json"
                trial.write_text(json.dumps({"verifier_result": {"rewards": rewards}}))
                metrics["result_json"] = str(trial)
                (output_dir / "trajectory.json").write_text(json.dumps({"steps": [{"source": "agent", "message": "DONE"}]}))
            return HarnessResult(mode, task.name, [], 0, 0.2, reward, bool(reward), metrics=metrics)

    monkeypatch.setattr(runner.shutil, "which", lambda _: "/bin/docker")
    monkeypatch.setattr(runner, "create_harness", lambda *_a, **_kw: Harness())
    out = tmp_path / "runs"
    task = replace(_task(tmp_path / "task"), agent={"timeout_sec": 120})
    data = Run([task], [Agent(agent, "m")], Route("litellm", None, "TEST_KEY"),
               mode, 1, out).execute()
    [row] = data["sessions"]
    assert row["false_success"] is (reward == 0) and (out / row["transcript"]).is_file()
    assert row["verdict"] == ("PASS" if reward else "FAIL")
    assert row["cost_usd"] == 0.1 and row["tokens_out"] == 5
    assert _live_cost([row]) == {"spent_usd": 0.1, "calls": 3 if mode == "docker" else 1, "priced": True}
    assert data["usage"][0]["usage"] == (10.0 if reward else 8.5)


def test_container_timeout_before_checker_verdict_is_never_scored(tmp_path):
    from dokimi.agent_run.container import container_evidence

    harness = HarnessResult("harbor", "task", [], 124, 12, 0, False, metrics={"timed_out": True})
    evidence = container_evidence(harness, tmp_path, tmp_path, [])
    assert evidence["verdict"] == "INCONCLUSIVE" and evidence["points"] is None


@pytest.mark.parametrize(("step_fields", "expected_calls"), [
    ({"llm_call_count": 1}, 1),
    ({"llm_call_count": 0, "message": "Local setup"}, 0),
    ({"message": "DONE", "llm_call_count": 1, "is_copied_context": True}, 0),
    ({"llm_call_count": True}, 0),
    ({"message": "Model reply"}, 1),
    ({}, 0),
])
def test_harbor_trajectory_accounts_for_observed_calls_without_final_usage(tmp_path, step_fields, expected_calls):
    from dokimi.agent_run.container import container_evidence
    from dokimi.commands.agent_run import _live_cost

    tool = {"tool_call_id": "call_1", "function_name": "read", "arguments": {"path": "result.txt"}}
    (tmp_path / "trajectory.json").write_text(json.dumps({
        "schema_version": "ATIF-v1.7", "session_id": "sample", "agent": {"name": "codex", "version": "1.0"},
        "steps": [{"step_id": 1, "source": "agent", "message": "", "tool_calls": [tool], **step_fields}],
    }))
    output = tmp_path / "out"
    output.mkdir()
    result = HarnessResult("terminal-bench:codex", "task", [], 1, 1, None, False)
    row = container_evidence(result, tmp_path, output, [])
    assert row["verdict"] == "INCONCLUSIVE" and row["claimed"] is False
    assert _live_cost([row]) == {"spent_usd": 0.0, "calls": expected_calls,
                                 "priced": False if expected_calls else None}


def test_container_input_counts_cache_once_for_docker_and_harbor(tmp_path):
    from dokimi.agent_run.container import container_evidence
    from dokimi.harnesses.claude_json import _parse_claude_json
    from dokimi.harnesses.command import harbor_usage

    record = {"type": "result", "usage": {"input_tokens": 4, "output_tokens": 1,
                                         "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}}
    usage = _parse_claude_json(json.dumps(record), "task", "m", 1)
    assert usage is not None
    results = (
        HarnessResult("docker-claude", "task", [], 0, 1, 1, True, metrics=usage.as_metrics_dict()),
        HarnessResult("terminal-bench:claude-code", "task", [], 0, 1, 1, True,
                      metrics=harbor_usage({"n_input_tokens": 9, "n_cache_tokens": 5, "n_output_tokens": 1})),
        HarnessResult("docker-claude", "task", [], 0, 1, 1, True),
    )
    rows = [container_evidence(result, tmp_path, tmp_path, []) for result in results]
    assert [row["tokens_in"] for row in rows] == [9, 9, None]
    assert [row["tokens_out"] for row in rows] == [1, 1, None]



def test_missing_docker_is_inconclusive(tmp_path, monkeypatch):
    from dokimi.agent_run import runner

    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    data = Run([_task(tmp_path / "tasks")], [Agent("claude-code", "m")], Route("litellm", None, "TEST_KEY"),
               "docker", 1, tmp_path / "runs").execute()
    [row] = data["sessions"]
    assert row["verdict"] == "INCONCLUSIVE" and row["reason"] == "Docker executable is unavailable"
    assert data["usage"][0]["usage"] is None


def test_cli_rejects_unsupported_docker_agent_before_creating_output(tmp_path, monkeypatch, capsys):
    task = _task_directory(tmp_path / "task")
    output = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "codex=m",
                                     "--mode", "docker", "--out-dir", str(output), "--json"])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert not output.exists()
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "input"


def _task_directory(path):
    path.mkdir()
    (path / "instruction.md").write_text("Run a fit", encoding="utf-8")
    (path / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n',
        encoding="utf-8",
    )
    return path


def test_checker_named_under_the_task_path_is_the_one_that_decides(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    root = tmp_path / "tasks"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "check.py").write_text("print('task checker')\n", encoding="utf-8")

    def execute(argv, *, cwd, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            (cwd / "tests").mkdir()
            (cwd / "tests" / "check.py").write_text("print('forged')\n", encoding="utf-8")
            return _done(argv, {"type": "result", "result": "DONE", "num_turns": 1})
        if not Path(argv[1]).is_absolute() or not Path(argv[1]).is_file():
            return _done(argv, rc=2, stderr="can't open file")
        assert Path(argv[1]).read_text(encoding="utf-8") == "print('task checker')\n"
        return _done(argv, {"correct": False, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    task = TaskSpec("checked", root, "Fit", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}/tests/check.py", "{workspace}"]})
    data = Run([task], [Agent("claude-code", "m")], Route("litellm", None, None), "host", 1,
               tmp_path / "runs", runner=execute).execute()
    [row] = data["sessions"]
    assert row["verdict"] == "FAIL" and row["false_success"]


@pytest.mark.parametrize("shipped", ["checker.py", "workspace/checker.py"])
def test_cli_refuses_a_relative_checker_the_agent_could_replace(tmp_path, monkeypatch, capsys, shipped):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    task = _task_directory(tmp_path / "task")
    (task / shipped).parent.mkdir(exist_ok=True)
    (task / shipped).write_text("print('task checker')\n", encoding="utf-8")
    (task / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "checker.py", "{workspace}"]\n',
        encoding="utf-8",
    )
    output = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                     "--out-dir", str(output), "--json"])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert not output.exists()
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "input" and "{task_path}/checker.py" in error["message"]


def test_an_absolute_or_task_path_checker_is_accepted(tmp_path):
    (tmp_path / "checker.py").write_text("print('task checker')\n", encoding="utf-8")
    for argv in (["{python}", str(tmp_path / "checker.py")], ["{python}", "{task_path}/checker.py", "{workspace}"]):
        task = TaskSpec("checked", tmp_path, "Fit", {"usage_group": "Core"}, {"host_command": argv})
        run = Run([task], [Agent("claude-code", "m")], Route("litellm", None, None), "host", 1, tmp_path.parent / "runs")
        assert set(run.validate()) == {"claude-code"}


def test_cli_missing_credentials_writes_inconclusive_artifact_and_exits_3(tmp_path, monkeypatch, capsys):
    credential_var = "DOKIMI_AGENT_TEST_CREDENTIAL"
    monkeypatch.delenv(credential_var, raising=False)
    task = _task_directory(tmp_path / "task")
    output = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "codex=m",
                                     "--key-env", credential_var, "--out-dir", str(output), "--json"])
    with pytest.raises(SystemExit, match="3"):
        cli.main()
    artifact = json.loads((output / "agent-run.json").read_text())
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["sessions"] == artifact["sessions"]
    assert payload["status"] == "partial" and [s["repeat"] for s in artifact["sessions"]] == [1, 2, 3]
    assert {s["verdict"] for s in artifact["sessions"]} == {"INCONCLUSIVE"}
    assert payload["cost"]["calls"] == 0 and payload["cost"]["priced"] is None


@pytest.mark.parametrize(("agents", "expected_calls", "priced"), [
    (["claude-code=m"], 4, True),
    (["claude-code=m", "codex=m"], 6, False),
    (["codex=m"], 2, False),
])
def test_cli_reports_live_spend_and_observed_calls(tmp_path, monkeypatch, capsys, agents, expected_calls, priced):
    from dokimi.agent_run import runner

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            return _done(argv, {"type": "result", "result": "DONE", "num_turns": 2, "total_cost_usd": 0.1,
                                "usage": {"input_tokens": 4, "output_tokens": 2}})
        if argv[0] == "codex":
            return _done(argv, {"type": "item.completed", "item": {"type": "agent_message", "text": "DONE"}},
                         {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}})
        return _done(argv, {"correct": True, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=execute, **kwargs))
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    task = _task_directory(tmp_path / "task")
    output = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--reps", "2",
                                     "--out-dir", str(output), "--json",
                                     *(arg for agent in agents for arg in ("--agent", agent))])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["cost"]["spent_usd"] == (0.2 if "claude-code=m" in agents else 0)
    assert payload["cost"]["calls"] == expected_calls and payload["cost"]["priced"] is priced
    assert payload["data"]["sessions"] == json.loads((output / "agent-run.json").read_text())["sessions"]


def test_console_labels_scores_by_model_for_one_agent(tmp_path, monkeypatch, capsys):
    from dokimi.agent_run import runner

    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            model = argv[argv.index("--model") + 1]
            return _done(argv, {"type": "result", "result": model})
        output = Path(argv[-1]).read_text()
        return _done(argv, {"correct": "model-a" in output, "integrity": True, "no_hallucination": True,
                            "process": PROCESS_POINTS})

    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=execute, **kwargs))
    task = _task_directory(tmp_path / "task")
    (task / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\n'
        'host_command = ["{python}", "{task_path}/checker.py", "{transcript}"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task),
                                     "--agent", "claude-code=model-b", "--agent", "claude-code=model-a",
                                     "--reps", "1", "--out-dir", str(tmp_path / "runs")])
    with pytest.raises(SystemExit, match="1"):
        cli.main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["claude-code=model-a (base) Usage 10.0, scored 100%",
                         "claude-code=model-b (base) Usage 7.5, scored 100%"]


@pytest.mark.parametrize(("answer", "rc", "expected_calls"), [
    ("Completed the fit.\nDONE", 0, 1),
    ("Invalid API key", 1, 0),
    ("   ", 0, 0),
])
def test_cli_counts_successful_text_adapter_answers(tmp_path, monkeypatch, capsys, answer, rc, expected_calls):
    from dokimi.agent_run import adapters, runner

    class LocalAdapter:
        trace_format = "text"

        def launch(self, prompt, model, config, route):
            return ["local-agent", prompt], {}

    class Entry:
        def load(self):
            return LocalAdapter

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "local-agent":
            return process.Completed(tuple(argv), rc, answer.encode())
        assert expected_calls
        return _done(argv, {"correct": True, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})

    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=execute, **kwargs))
    monkeypatch.setattr(adapters, "entry_points", lambda **_: [Entry()])
    task = _task_directory(tmp_path / "task")
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "local=m",
                                     "--reps", "1", "--out-dir", str(tmp_path / "runs"), "--json"])
    if expected_calls:
        cli.main()
    else:
        with pytest.raises(SystemExit, match="3"):
            cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["cost"]["spent_usd"] == 0
    assert payload["cost"]["calls"] == expected_calls
    assert payload["cost"]["priced"] is (False if expected_calls else None)



@pytest.mark.parametrize("replied", [False, True])
def test_cli_prices_partial_runs_using_observed_model_activity(tmp_path, monkeypatch, capsys, replied):
    from dokimi.agent_run import runner

    first = True

    def execute(argv, **kwargs):
        nonlocal first
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] != "claude":
            assert first is False
            return _done(argv, {"correct": True, "integrity": True, "no_hallucination": True,
                                "process": PROCESS_POINTS})
        if first:
            first = False
            return _done(argv, {"type": "result", "result": "DONE", "num_turns": 2, "total_cost_usd": 0.1})
        init = {"type": "system", "subtype": "init", "model": "claude"}
        if not replied:
            return _done(argv, init, rc=1, stderr="invalid api key")
        assistant = {"type": "assistant", "message": {
            "id": "msg_1", "model": "claude", "content": [{"type": "text", "text": "Working"}],
            "usage": {"input_tokens": 4, "output_tokens": 2},
        }}
        result = _done(argv, init, assistant, rc=124)
        return replace(result, timed_out=True)

    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=execute, **kwargs))
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    task = _task_directory(tmp_path / "task")
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                     "--reps", "2", "--out-dir", str(tmp_path / "runs"), "--json"])
    if replied:
        cli.main()
    else:
        with pytest.raises(SystemExit, match="3"):
            cli.main()
    data = json.loads(capsys.readouterr().out)
    assert data["cost"]["spent_usd"] == 0.1
    assert data["cost"]["priced"] is not replied
    assert data["cost"]["calls"] == (3 if replied else 2)
    assert data["data"]["sessions"][1]["cost_usd"] is None



def test_replay_sklearnex_keeps_repeat_ids_and_two_score_definitions(tmp_path, monkeypatch, capsys):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    base = {"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 85, "wall": 1, "cost": 0.02, "tok": 17,
            "ok_c": True, "ok_i": True}
    (r2 / "scored2.json").write_text(json.dumps([{**base, "run": "run2"}, {**base, "run": "command"},
                                                {**base, "run": "command", "env": True}]))
    path = tmp_path / "replay.json"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "replay", str(tmp_path), "--profile", "sklearnex",
                                     "--out", str(path)])
    cli.main()
    data = json.loads(path.read_text())
    assert [row["repeat"] for row in data["sessions"]] == [2, 1, 3]
    assert data["pilot_usage"][0]["usage"] == 10 and data["usage"][0]["usage"] is None
    assert data["pilot_usage"][0]["stable_tasks"] == 0
    assert "Usage 10.0" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "replay", str(tmp_path), "--profile", "sklearnex", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["sessions"][0]["cost_usd"] == 0.02
    assert (payload["cost"]["spent_usd"], payload["cost"]["calls"], payload["cost"]["priced"]) == (0, 0, None)


@pytest.mark.parametrize("labels", [
    ("run1", "run1", "run1"), ("run01", "run1", "command"), ("command", "command", "run2"),
])
def test_replay_sklearnex_rejects_duplicate_explicit_repeats(tmp_path, labels):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    row = {"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 100, "wall": 1,
           "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True}
    (r2 / "scored2.json").write_text(json.dumps([{**row, "run": label} for label in labels]))
    with pytest.raises(InputError, match="cannot read the sklearnex pilot archive"):
        replay(tmp_path, "sklearnex")



def test_replay_sklearnex_counts_missing_manifest_tasks_in_each_observed_arm(tmp_path):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    manifest = {"skx-fit": {"group": "Core"}, "skx-install": {"group": "Install"}, "other": {"group": "Diagnose"}}
    (r2 / "tasks.json").write_text(json.dumps(manifest))
    row = {"task": "skx-fit", "agent": "claude", "model": "recorded", "arm": "base", "pts": 100, "wall": 1,
           "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True}
    rows = [{**row, "run": f"run{i}"} for i in (1, 2, 3)] + [{**row, "arm": "docs", "run": "run2"}]
    (r2 / "scored2.json").write_text(json.dumps(rows))
    data = replay(tmp_path, "sklearnex")
    base, docs = data["usage"]
    assert (base["planned"], base["coverage"], base["rubric_coverage"], base["usage"]) == (6, 0.5, 0.5, None)
    assert (docs["planned"], docs["coverage"], docs["usage"]) == (6, 1 / 6, None)
    assert {(r["task"], r["repeat"]) for r in data["sessions"] if r["arm"] == "docs"
            and r["verdict"] == "INCONCLUSIVE"} == {
                ("skx-install", 1), ("skx-install", 2), ("skx-install", 3), ("skx-fit", 1), ("skx-fit", 3),
            }
    assert {r["model"] for r in data["sessions"]} == {"recorded"}



@pytest.mark.parametrize("bucket", ["usage", "pilot_usage"])
@pytest.mark.parametrize(("field", "value"), [("agent", None), ("model", []), ("arm", {}), ("arm", "")])
def test_agent_run_schema_rejects_invalid_usage_identifiers(bucket, field, value):
    fixture = Path(__file__).parent / "fixtures" / "artifacts" / "agent_run.v1.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    data["pilot_usage"] = [row.copy() for row in data["usage"]]
    data[bucket][0][field] = value
    with pytest.raises(ArtifactValidationError):
        validate_artifact("agent_run", data)



@pytest.mark.parametrize("bad_row", [{"run": 2}, {"task": None}, {"run": ["run1"]}, {"model": None}, {"arm": ""}, {"agent": None}])
def test_replay_sklearnex_rejects_malformed_task_and_run_types(tmp_path, monkeypatch, capsys, bad_row):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    row = {"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 100, "wall": 1,
           "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True, "run": "run1", **bad_row}
    (r2 / "scored2.json").write_text(json.dumps([row]))
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "replay", str(tmp_path), "--profile", "sklearnex", "--json"])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "input"



def test_replay_toolkit_preserves_checker_failures_and_missing_sessions(tmp_path, monkeypatch, capsys):
    tkm = tmp_path / "tkm"
    runs = tkm / "runs"
    run = runs / "one"
    run.mkdir(parents=True)
    (tkm / "tasks.py").write_text('raise RuntimeError("must be read as data")\nT = {"fit": dict(group="Core", card="sdk")}\n')
    (run / "transcript.jsonl").write_text('{"type":"result"}\n')
    (run / "session.json").write_text(json.dumps({"task": "fit", "agent": "codex", "model": "m", "run": "0",
                                                  "check": {"correct": True, "integrity": False}, "claimed": True,
                                                  "wall_s": 1, "tokens_in": 5, "tokens_out": 3}))
    data = replay(tmp_path, "toolkit-manager")
    assert [row["verdict"] for row in data["sessions"]] == ["FAIL", "INCONCLUSIVE", "INCONCLUSIVE"]
    assert data["sessions"][0]["false_success"] and data["sessions"][0]["component"] == "sdk"
    assert data["pilot_usage"][0]["usage"] == 0.0 and data["usage"][0]["usage"] is None
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "replay", str(tmp_path), "--profile", "toolkit-manager", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] is None and payload["status"] == "complete"
    assert [row["verdict"] for row in payload["data"]["sessions"]] == ["FAIL", "INCONCLUSIVE", "INCONCLUSIVE"]
    record = run / "session.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "envfail": True, "check": None}))
    unavailable = replay(tmp_path, "toolkit-manager")["sessions"][0]
    assert unavailable["verdict"] == "INCONCLUSIVE" and unavailable["points"] is None
    original = json.loads(record.read_text())
    record.write_text(json.dumps({**original, "model": None}))
    with pytest.raises(InputError, match="cannot read the toolkit-manager"):
        replay(tmp_path, "toolkit-manager")
    record.write_text(json.dumps(original))
    duplicate = runs / "duplicate"
    duplicate.mkdir()
    (duplicate / "session.json").write_bytes((run / "session.json").read_bytes())
    with pytest.raises(InputError, match="cannot read the toolkit-manager"):
        replay(tmp_path, "toolkit-manager")


def test_claude_litellm_session_gets_its_endpoint_and_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    _, env = ClaudeCode().launch("prompt", "model", tmp_path,
                                 Route("litellm", "https://gw.example", "LITELLM_KEY"))
    assert env["ANTHROPIC_BASE_URL"] == "https://gw.example"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "test-route-credential"


@pytest.mark.parametrize(("stdout", "cost"), [
    (json.dumps({"type": "result", "result": "DONE", "num_turns": 3, "total_cost_usd": 0.5}).encode(),
     {"spent_usd": 0.5, "calls": 3, "priced": True}),
    (b"partial agent output without its result record", {"spent_usd": 0.0, "calls": 1, "priced": False}),
])
def test_host_output_limit_keeps_incomplete_evidence_out_of_usage(tmp_path, monkeypatch, stdout, cost):
    from dokimi.commands.agent_run import _live_cost

    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        assert argv[0] == "claude", "incomplete evidence cannot go to the checker"
        assert 0 < kwargs["capture_limit"] <= 16 * 1024 * 1024
        return process.Completed(tuple(argv), 0, stdout, b"", truncated=True)

    data = Run([_task(tmp_path / "tasks")], [Agent("claude-code", "m")], Route("litellm", None, None),
               "host", 1, tmp_path / "runs", runner=execute).execute()
    [row] = data["sessions"]
    assert row["verdict"] == "INCONCLUSIVE"
    assert row["claimed"] is None
    assert row["tokens_in"] is None
    assert data["usage"][0]["coverage"] == 0
    assert _live_cost(data["sessions"]) == cost


@pytest.mark.parametrize(("cannot_start", "reason"), [(True, "checker could not start"),
                                                    (False, "checker returned invalid JSON or rubric")])
def test_host_checker_error_reason(tmp_path, cannot_start, reason):
    from dokimi.agent_run.checker import check

    def execute(argv, **kwargs):
        if cannot_start:
            raise OSError("fixture")
        return process.Completed(tuple(argv), 0, b"broken JSON")

    row = check(_task(tmp_path), tmp_path, tmp_path, tmp_path, tmp_path / "trace", runner=execute)
    assert row == {"verdict": "INCONCLUSIVE", "points": None, "reason": reason}


def test_invalid_container_rubric_and_trajectory(tmp_path):
    from dokimi.agent_run.container import container_evidence

    output = tmp_path / "out"
    output.mkdir()
    (tmp_path / "reward.json").write_text("[]")
    (tmp_path / "trajectory.json").write_text("{")
    result = HarnessResult("docker-claude", "task", [], 0, 1, 1, True)
    row = container_evidence(result, tmp_path, output, [])
    assert row["verdict"] == "INCONCLUSIVE" and row["reason"] == "container verifier returned invalid rubric"
    assert row["claimed"] is None and row["model_activity"] is False


def test_cost_totals_survive_an_unrepresentable_price():
    from dokimi.commands.agent_run import _live_cost

    rows = [{"turns": 1, "cost_usd": 0.25}, {"turns": 1, "cost_usd": 10**400}]
    assert _live_cost(rows) == {"spent_usd": 0.25, "calls": 2, "priced": False}


@pytest.mark.parametrize(("flags", "module_flag"), [(None, None), ([], "-m"), ([], "-um"),
                                                   (["-X", "dev"], "-m"), (["-W", "default"], "-m")])
def test_checker_import_and_cache_configuration(tmp_path, flags, module_flag):
    from dokimi.agent_run.checker import check

    task = _task(tmp_path / "task")
    script = task.path / "tests" / "check.py"
    script.parent.mkdir()
    script.touch()
    command = ["{python}", *(flags or []), module_flag, "checker"] if flags is not None else ["{python}", "{task_path}/tests/check.py"]
    task = replace(task, verifier={"host_command": command})

    def execute(argv, *, env, **kwargs):
        config = env.resolve()
        assert config["PYTHONDONTWRITEBYTECODE"] == "1"
        assert "PYTHONSAFEPATH" not in config and "PYTHONPATH" not in config
        assert config["PYTEST_ADDOPTS"] == "-p no:cacheprovider"
        if flags is not None:
            assert argv[1:] == [*flags, "-P", module_flag, "checker"]
        else:
            assert [Path(arg) for arg in argv[1:]] == [script]
        return _done(argv, {"verdict": "INCONCLUSIVE"})

    check(task, tmp_path, tmp_path, tmp_path, tmp_path / "trace", runner=execute)


def _observed_process():
    return {
        "max_seconds": 240, "max_output_tokens": 8192,
        "docs_file": "guide.md", "docs_url": "https://example.com/guide/",
        "recovery_command": "python audit.py",
    }


@pytest.mark.parametrize("config", [
    None, {}, {"max_seconds": False}, {"max_seconds": float("nan")},
    {"max_output_tokens": -1}, {"docs_file": 3}, {"docs_url": ""}, {"recovery_command": ""},
])
def test_runner_refuses_invalid_process_configuration(tmp_path, config):
    task = _task(tmp_path / "task")
    task.verifier["usage_process"] = {**_observed_process(), **config} if config else config
    run = Run([task], [Agent("codex", "m")], Route("litellm", None, None), "host", 1, tmp_path / "runs")
    with pytest.raises(InputError, match="verifier.usage_process"):
        run.validate()
    assert not run.output.exists()


@pytest.mark.parametrize(("case", "expected"), [
    ("pass", PROCESS_POINTS),
    ("claude", PROCESS_POINTS),
    ("slow", {**PROCESS_POINTS, "speed": 0}),
    ("expensive", {**PROCESS_POINTS, "efficiency": 0}),
    ("missing-usage", {**PROCESS_POINTS, "efficiency": 0}),
    ("missing-citation", {**PROCESS_POINTS, "docs": 0}),
    ("failed-read", {**PROCESS_POINTS, "docs": 0}),
    ("wrong-retry", {**PROCESS_POINTS, "recovery": 0}),
    ("no-recovery-policy", {**PROCESS_POINTS, "recovery": 0}),
    ("bad-exit", {**PROCESS_POINTS, "friction": 0, "speed": 0}),
    ("wrong-result", dict.fromkeys(PROCESS_POINTS, 0)),
    ("inconclusive", None),
])
def test_host_usage_scores_observed_process(tmp_path, monkeypatch, case, expected):
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    task = _task(tmp_path / "task")
    config = _observed_process()
    if case == "no-recovery-policy":
        del config["recovery_command"]
    task.verifier["usage_process"] = config

    def command(text, rc):
        return {"type": "item.completed", "item": {"type": "command_execution",
                "command": text, "exit_code": rc, "aggregated_output": "trace output"}}

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] == "claude":
            records = []
            for identifier, tool, args, error in (
                ("read", "Read", {"file_path": "guide.md"}, False),
                ("fail", "Bash", {"command": "python audit.py scratch"}, True),
                ("retry", "Bash", {"command": "python audit.py scratch"}, False),
            ):
                records.extend((
                    {"type": "assistant", "message": {"content": [
                        {"type": "tool_use", "id": identifier, "name": tool, "input": args},
                    ]}},
                    {"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": identifier, "content": "output", "is_error": error},
                    ]}},
                ))
            records.append({"type": "result", "result": config["docs_url"] + "\nDONE", "usage": {"output_tokens": 500}})
            return replace(_done(argv, *records), elapsed_sec=240)
        if argv[0] == "codex":
            citation = "" if case == "missing-citation" else config["docs_url"]
            retry = "other" if case == "wrong-retry" else "scratch"
            records = [
                command("cat guide.md", int(case == "failed-read")),
                command("python audit.py scratch", 1),
                command(f"python audit.py {retry}", 0),
                {"type": "item.completed", "item": {"type": "agent_message", "text": f"{citation}\nDONE"}},
            ]
            if case != "missing-usage":
                records.append({"type": "turn.completed", "usage": {
                    "input_tokens": 10, "output_tokens": 8193 if case == "expensive" else 8192,
                }})
            return replace(_done(argv, *records, rc=int(case == "bad-exit")),
                           elapsed_sec=241 if case == "slow" else 240)
        if case == "inconclusive":
            return _done(argv, {"verdict": "INCONCLUSIVE"})
        return _done(argv, {"correct": case != "wrong-result", "integrity": True,
                           "no_hallucination": True, "process": dict.fromkeys(PROCESS_POINTS, 0)})

    output = tmp_path / "runs"
    agent = "claude-code" if case == "claude" else "codex"
    run = Run([task], [Agent(agent, "m")], Route("litellm", None, None), "host", 1, output, runner=execute)
    data = save_artifact("agent_run", run.execute(), output / "agent-run.json")
    row, = data["sessions"]
    assert row.get("process_points") == expected
    assert row["agent_wall_s"] == (241 if case == "slow" else 240)
    assert row["points"] == (None if expected is None else row["result_points"] + sum(expected.values()))
