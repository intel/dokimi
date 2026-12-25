# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#2292: a line a model or an agent CLI prints holding a number the parser cannot convert is read as a line that
is not JSON is. None of the changed readers reads TOML."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from docker_cli_fake import DockerCLI
from repo_eval_fixture import FakeRunner, cli_parser, fake_harness, make_repo

import dokimi.eval.agent_runner as agent_runner
from dokimi import process
from dokimi.external import skillopt
from dokimi.files import InputError
from dokimi.harnesses import load_task
from dokimi.harnesses.agent_sandbox import LEAK_CLASSES, parse_probe_output
from dokimi.harnesses.claude_json import _last_json_object, result_event
from dokimi.harnesses.registry import create_harness
from dokimi.harnesses.skill_treatment import stream_stats
from dokimi.process import reply
from dokimi.repos import reach, runner, sign_in, skill_reach
from dokimi.repos.container import ContainerResult
from dokimi.repos.events import convert
from dokimi.repos.harness_profile import load_profile
from dokimi.scorecard.record_findings import _last_read
from dokimi.treatments.base import Tool
from tests.unconvertible_numbers import CONTROL, HUGE, SHAPES, json_with_number

ALL_SHAPES = pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)


@ALL_SHAPES
def test_tool_arguments_holding_the_number_are_not_valid_json(value):
    args, problem = agent_runner._parse_arguments(f'{{"n": {value}}}')
    assert args == {}
    assert problem.startswith("arguments are not valid JSON (") and problem.endswith(")")


def test_tool_arguments_keep_their_other_answers():
    with pytest.raises(json.JSONDecodeError) as broken:
        json.loads("{")
    assert agent_runner._parse_arguments("{") == ({}, f"arguments are not valid JSON ({broken.value.msg})")
    assert agent_runner._parse_arguments(f'{{"n": {CONTROL}}}') == ({"n": float("inf")}, None)


class _Tool(Tool):
    name = "search"

    def __init__(self):
        self.queries: list = []

    def call(self, **kwargs) -> str:
        self.queries.append(kwargs)
        return "found"


def test_the_agent_loop_lets_the_model_retry_a_call_holding_the_number(monkeypatch):
    def call(arguments: str):
        function = SimpleNamespace(name="search", arguments=arguments)
        return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id="c", type="function", function=function)])

    steps = [call(f'{{"q": {HUGE}}}'), call('{"q": 1}'), SimpleNamespace(content="done", tool_calls=None)]
    monkeypatch.setattr(agent_runner, "chat_completion", lambda messages, model, **kw: SimpleNamespace(
        choices=[SimpleNamespace(message=steps.pop(0), finish_reason="stop")], usage=None))
    tool = _Tool()
    result = agent_runner.run_agent_loop("q", [tool], model="m")
    assert [r.get("error") for r in result["transcript"]] == ["malformed_args", None]
    assert tool.queries == [{"q": 1}]


def _skillopt(monkeypatch, stdout: str) -> dict:
    monkeypatch.setattr(skillopt.process, "run", lambda *a, **k: reply(stdout))
    return skillopt._worker(Path("python"), {})


@ALL_SHAPES
def test_a_skillopt_reply_holding_the_number_is_an_invalid_response(monkeypatch, value):
    with pytest.raises(InputError, match="SkillOpt worker returned an invalid response"):
        _skillopt(monkeypatch, json_with_number({"version": skillopt.skillopt_worker.VERSION}, value))


def test_a_skillopt_reply_holding_a_float_past_the_range_is_read(monkeypatch):
    payload = _skillopt(monkeypatch, json_with_number({"version": skillopt.skillopt_worker.VERSION}, CONTROL))
    assert payload["n"] == float("inf")


SEALED = {k: "closed" for k in LEAK_CLASSES}


@ALL_SHAPES
def test_a_probe_line_holding_the_number_is_passed_over(value):
    bad = json_with_number({k: "open" for k in LEAK_CLASSES}, value)
    assert parse_probe_output(f"{json.dumps(SEALED)}\n{bad}\n") == SEALED
    assert parse_probe_output(bad) == {k: "untested" for k in LEAK_CLASSES}


def test_a_probe_line_holding_a_float_past_the_range_is_the_result():
    opened = {k: "open" for k in LEAK_CLASSES}
    assert parse_probe_output(f"{json.dumps(SEALED)}\n{json_with_number(opened, CONTROL)}\n") == opened


RESULT = {"type": "result", "subtype": "success", "result": "earlier"}


@ALL_SHAPES
def test_the_result_readers_pass_over_a_line_holding_the_number(value):
    bad = json_with_number({**RESULT, "result": "bad"}, value)
    stdout = f"{json.dumps(RESULT)}\n{bad}\n"
    assert _last_json_object(stdout) == RESULT
    assert result_event(stdout) == RESULT
    assert _last_json_object(bad) is None
    assert result_event(bad) is None


@ALL_SHAPES
def test_a_printed_block_holding_the_number_is_no_object(value):
    assert _last_json_object('log\n{\n"n": ' + value + "\n}\n") is None


def test_the_result_readers_read_a_float_past_the_range():
    last = json_with_number({**RESULT, "result": "last"}, CONTROL)
    stdout = f"{json.dumps(RESULT)}\n{last}\n"
    assert _last_json_object(stdout)["result"] == "last"
    assert result_event(stdout)["result"] == "last"
    assert _last_json_object('log\n{\n"n": ' + CONTROL + "\n}\n") == {"n": float("inf")}


def _tool_use(name: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": name, "name": name, "input": {}}]}}


def _stream(value: str) -> str:
    middle = json_with_number(_tool_use("Middle"), value)
    return f"{json.dumps(_tool_use('Before'))}\n{middle}\n{json.dumps(_tool_use('After'))}\n"


@ALL_SHAPES
def test_stream_stats_skips_a_line_holding_the_number(value):
    assert stream_stats(_stream(value))["tool_calls"] == {"Before": 1, "After": 1}


def test_stream_stats_counts_a_line_holding_a_float_past_the_range():
    assert stream_stats(_stream(CONTROL))["tool_calls"] == {"Before": 1, "Middle": 1, "After": 1}


def _claude(text: str) -> dict:
    block = {"type": "tool_use", "id": text, "name": "Bash", "input": {"command": text}}
    return {"type": "assistant", "message": {"content": [block]}}


def _codex(text: str) -> dict:
    return {"type": "item.completed",
            "item": {"type": "command_execution", "id": text, "command": text, "exit_code": 0}}


def _copilot(text: str) -> dict:
    return {"type": "tool.execution_start",
            "data": {"toolCallId": text, "toolName": "bash", "arguments": {"command": text}}}


TRACES = {"claude-stream-json": _claude, "codex-json": _codex, "copilot-json": _copilot}


def _trace(fmt: str, value: str):
    event = TRACES[fmt]
    lines = [json.dumps(event("echo a")), json_with_number(event("echo b"), value), json.dumps(event("echo c"))]
    return convert(fmt, "\n".join(lines) + "\n")


def _commands(transcript) -> list[str]:
    return [e["text"] for e in transcript.events if e["kind"] == "command"]


@ALL_SHAPES
@pytest.mark.parametrize("fmt", TRACES)
def test_a_trace_line_holding_the_number_is_dropped_and_the_rest_read(fmt, value):
    transcript = _trace(fmt, value)
    assert (transcript.dropped_lines, transcript.errors) == (1, ["line 2: not JSON"])
    assert _commands(transcript) == ["echo a", "echo c"]


@pytest.mark.parametrize("fmt", TRACES)
def test_a_trace_line_holding_a_float_past_the_range_is_read(fmt):
    transcript = _trace(fmt, CONTROL)
    assert (transcript.dropped_lines, _commands(transcript)) == (0, ["echo a", "echo b", "echo c"])


# -- the callers that have no handler of their own ---------------------------------------------------------------

BAD_LINE = json_with_number({"type": "x"}, HUGE)


def _signed_in_stdout() -> str:
    return "\n".join([BAD_LINE, json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                             "num_turns": 1, "result": "ok", "total_cost_usd": 0.04})])


def test_the_host_sign_in_check_reads_past_the_line(tmp_path, monkeypatch):
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    charges: list = []
    sign_in.check_signed_in(load_profile("claude-code"), process.Env.only(()), "m", on_cost=charges.append,
                            runner=lambda *a, **k: reply(_signed_in_stdout()))
    assert charges == [0.04]


def test_the_container_sign_in_check_reads_past_the_line(tmp_path, monkeypatch):
    class Container:
        def run(self, spec, *, stdout, stderr, timeout_s):
            stdout.write_text(_signed_in_stdout(), encoding="utf-8")
            return ContainerResult(returncode=0, timed_out=False, wall_s=0.1)

    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    monkeypatch.setattr(runner, "agent_layout", lambda ctx, run_dir, task: ([], {}))
    monkeypatch.setattr(runner, "agent_network", lambda opts, ctx, task: "bridge")
    opts = SimpleNamespace(profile=load_profile("claude-code"), model="m", harness_bin=tmp_path / "claude",
                           timeout_s=300, egress_proxy=False)
    ctx = SimpleNamespace(image="img", runner=Container())
    assert sign_in.check_container_signed_in(ctx, opts, object(), tmp_path / "_eval") == 0.04


def test_a_reach_scenario_reads_past_the_line(tmp_path, monkeypatch):
    monkeypatch.setattr(reach.process, "run", lambda *a, **k: reply(_signed_in_stdout()))
    transcript, row = reach._run_scenario(load_profile("claude-code"), reach.Scenario("s", "", "none"), "m", tmp_path,
                                          tmp_path / "config", None, 1, 0.1, 60, False)
    assert (row["error"], row["cost_usd"], transcript.answer) == (None, 0.04, "ok")


def test_a_skill_reach_scenario_reads_past_the_line(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_reach.process, "run", lambda *a, **k: reply(_signed_in_stdout()))
    roots = {name: tmp_path / name for name in ("config", "project", "home")}
    for root in roots.values():
        root.mkdir()
    transcript, row = skill_reach._run_scenario(load_profile("claude-code"), "s", "", "m", roots, None, 1, 0.1, 60)
    assert (row["error"], row["cost_usd"], transcript.answer) == (None, 0.04, "ok")


def test_the_docker_probe_solver_reports_its_probe_untested(tmp_path):
    task = tmp_path / "demo-task"
    (task / "environment").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "tests" / "test.sh").write_text("exit 0", encoding="utf-8")
    (task / "instruction.md").write_text("Fix it.", encoding="utf-8")
    (task / "task.toml").write_text("[agent]\ntimeout_sec = 30\n", encoding="utf-8")
    probe = json_with_number(SEALED, HUGE)
    docker = DockerCLI(answer=lambda call: reply(probe) if call.argv[0] == "sh" else None)
    result = create_harness("docker-probe-host", runner=docker).run(load_task(task), output_dir=tmp_path / "out")
    assert result.metrics["isolation_probe"] == {k: "untested" for k in LEAK_CLASSES}
    assert result.reward == 0.0


def test_the_findings_reader_names_the_last_file_read_past_the_line(tmp_path):
    call = {"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": "docs/a.md"}}
    lines = [json.dumps({"type": "assistant", "message": {"content": [call]}}), BAD_LINE]
    (tmp_path / "t.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert _last_read({"agent": "claude-code", "transcript": "t.jsonl"}, tmp_path.resolve()) == "docs/a.md"


def test_repo_run_grades_a_cell_whose_trace_has_the_line(tmp_path, monkeypatch):
    root, _ = make_repo(tmp_path)
    exe, profile = fake_harness(tmp_path)
    fake = FakeRunner()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: fake)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    real = runner.convert
    monkeypatch.setattr(runner, "convert", lambda trace, raw, workspace: real(trace, raw + BAD_LINE + "\n", workspace))
    out = tmp_path / "runs"
    args = cli_parser().parse_args(
        ["repo", "run", str(root), "--manifest", ".agent-eval/repo-eval.yaml", "--harness", str(profile),
         "--bin", str(exe), "--model", "m-1", "--name", "b1", "--out", str(out), "--cache-root", str(out / "caches"),
         "--agent-network", "host", "--arm", "guidance:raw", "--task", "fix_add"])
    args.func(args)
    (result,) = (out / "b1").glob("*/result.json")
    record = json.loads(result.read_text(encoding="utf-8"))
    assert (record["grade"]["status"], record["grade"]["success"]) == ("graded", True)
    assert (record["agent"]["cost_usd"], record["agent"]["charged_usd"]) == (0.01, 0.01)
    assert record["process"]["tool_calls"] == 1
    assert record["agent"]["trace_errors"][0].endswith(": not JSON")
