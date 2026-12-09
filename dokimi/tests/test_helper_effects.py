# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
import tomllib
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.helpers import Helper, helper_effects
from dokimi.agent_run.runner import Agent, Run, task_control_digest
from dokimi.agent_run.scoring import PROCESS_POINTS
from dokimi.artifacts import save_artifact
from dokimi.harnesses.tasks import TaskSpec
from dokimi.utils import InputError


def test_helper_is_required_and_negative_effect_on_one_agent_fails():
    rows = [{"task": "fit", "group": "Core", "model": "m", "agent": agent, "arm": arm, "repeat": rep,
             "verdict": "PASS", "claimed": True, "points": points}
            for agent, arm, points in [("codex", "base", 90), ("codex", "skill", 80),
                                       ("claude", "base", 70), ("claude", "skill", 90)] for rep in range(1, 4)]
    helper = Helper("skill", Path("skills"))
    assert helper_effects(rows, (), 3)["status"] == "FAIL"
    report = helper_effects(rows, (helper,), 3)
    assert report["status"] == "FAIL"
    assert report["qualifying_helpers"] == []
    assert [r["effect"] for r in report["comparisons"]] == pytest.approx([2, -1])
    for row in rows:
        if row["agent"] == "codex" and row["arm"] == "skill":
            row["points"] = 90
    assert helper_effects(rows, (helper,), 3)["qualifying_helpers"] == ["skill"]
    rows.pop()
    assert helper_effects(rows, (helper,), 3)["status"] == "INCONCLUSIVE"


def test_helper_overlay_changes_only_treated_workspace(tmp_path):
    overlay = tmp_path / "helper"
    (overlay / "workspace").mkdir(parents=True)
    (overlay / "workspace" / "AGENTS.md").write_text("Use docs/index.md.\n", encoding="utf-8")
    (overlay / "codex-mcp.toml").write_text('[mcp_servers.docs]\nurl="https://example.org/mcp"\n', encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    (config / "config.toml").write_text('model_provider="dokimi"\n', encoding="utf-8")
    treated, baseline = tmp_path / "treated", tmp_path / "baseline"
    treated.mkdir()
    baseline.mkdir()
    helper = Helper("docs", overlay).validate()
    helper.install(treated, config, "codex", ["codex"])
    assert (treated / "AGENTS.md").read_text() == "Use docs/index.md.\n"
    assert not (baseline / "AGENTS.md").exists()
    assert tomllib.loads((config / "config.toml").read_text(encoding="utf-8"))["mcp_servers"] == {
        "docs": {"url": "https://example.org/mcp"},
    }


@pytest.mark.parametrize("fragment", [
    '[mcp_servers.docs]\nurl = "https://example.org/mcp"\n',
    'mcp_servers = { docs = { url = "https://example.org/mcp" } }\n',
    'mcp_servers.docs.url = "https://example.org/mcp"\n',
])
def test_codex_mcp_helper_preserves_the_generated_provider(tmp_path, monkeypatch, fragment):
    from dokimi.agent_run import adapters

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "fake-model-key")
    config = tmp_path / "config"
    config.mkdir()
    route = Route("litellm", None, None)
    argv, _ = adapters.Codex().launch("prompt", "m", config, route)
    config_file = config / "config.toml"
    original = tomllib.loads(config_file.read_text(encoding="utf-8"))
    (tmp_path / "codex-mcp.toml").write_text(fragment, encoding="utf-8")
    helper = Helper("docs", tmp_path).validate()
    helper.install(tmp_path / "workspace", config, "codex", argv)
    assert tomllib.loads(config_file.read_text(encoding="utf-8")) == original | tomllib.loads(fragment)


@pytest.mark.parametrize("text", ['{"mcpServers": {}}', '{"mcpServers": []}', '{invalid'])
def test_helper_rejects_empty_or_malformed_mcp(tmp_path, text):
    (tmp_path / "claude-mcp.json").write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match="invalid MCP configuration"):
        Helper("docs", tmp_path).validate()


@pytest.mark.parametrize("launcher", [["claude"], ["node.exe", "C:/npm/claude/cli.js"]])
def test_mcp_treatment_does_not_silently_pass_for_unconfigured_agent(tmp_path, launcher):
    mcp = tmp_path / "claude-mcp.json"
    mcp.write_text('{"mcpServers":{"docs":{"url":"https://example.org/mcp"}}}', encoding="utf-8")
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/AGENTS.md").write_text("Use the docs MCP server.\n", encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    helper = Helper("mcp", tmp_path).validate()
    assert helper.applies_to("claude-code")
    assert not helper.applies_to("codex")
    argv = [*launcher, "-p", "--", "Which package is current?"]
    helper.install(tmp_path / "treated", config, "claude-code", argv)
    assert argv == [*launcher, "-p", "--strict-mcp-config", "--mcp-config", str(config / mcp.name),
                    "--", "Which package is current?"]
    assert (config / mcp.name).read_bytes() == mcp.read_bytes()


@pytest.mark.parametrize(("file", "fragment", "required"), [
    ("claude-mcp.json",
     '{"mcpServers":{"docs":{"url":"https://example.org/mcp","headers":{"Authorization":"${DOCS_TOKEN}"}}}}', True),
    ("claude-mcp.json",
     '{"mcpServers":{"docs":{"url":"https://example.org/mcp","headers":{"Authorization":"${DOCS_TOKEN:-none}"}}}}', False),
    ("codex-mcp.toml",
     '[mcp_servers.docs]\nurl="https://example.org/mcp"\nbearer_token_env_var="DOCS_TOKEN"\n', True),
])
def test_validate_requires_referenced_credentials_without_defaults(tmp_path, monkeypatch, file, fragment, required):
    monkeypatch.delenv("DOCS_TOKEN", raising=False)
    (tmp_path / file).write_text(fragment, encoding="utf-8")
    helper = Helper("docs", tmp_path)
    if required:
        with pytest.raises(InputError, match=rf"{file}.*DOCS_TOKEN"):
            helper.validate()
    else:
        helper.validate()


def test_helper_validation_names_the_invalid_config_and_expected_key(tmp_path):
    (tmp_path / "codex-mcp.toml").write_text('[mcp_servers.docs]\nurl="example"\n[extra]\n', encoding="utf-8")
    with pytest.raises(InputError, match="codex-mcp.toml needs exactly the mcp_servers table"):
        Helper("docs", tmp_path).validate()


def test_runner_matches_base_and_each_installed_helper(tmp_path, monkeypatch):
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "fake-model-key")
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    task = TaskSpec("fit", task_dir, "Fit data", {"usage_group": "Core", "source": "synthetic"},
                    {"host_command": ["{python}", "{task_path}", "{workspace}"]})
    controls = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": task_control_digest(task_dir)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: controls)
    seen = []

    def execute(argv, *, cwd, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            payload = {}
        elif argv[0] == "claude":
            files = {name for name in ("AGENTS.md", "index.md") if (cwd / name).is_file()}
            seen.append(files)
            if files:
                file, = files
                assert (cwd / file).read_text() == "Fit documentation.\n"
            if len(seen) == 2:
                (tmp_path / "agents/workspace/AGENTS.md").write_text("Changed mid-run.\n", encoding="utf-8")
            (cwd / "used-help").write_text(str(bool(files)), encoding="utf-8")
            payload = {"type": "result", "result": "DONE"}
        else:
            helped = (Path(argv[-1]) / "used-help").read_text(encoding="utf-8") == "True"
            payload = {"correct": True, "integrity": True, "no_hallucination": True,
                       "process": {**PROCESS_POINTS, "docs": 10 if helped else 0}}
        return process.Completed(tuple(argv), 0, json.dumps(payload).encode(), b"")

    for name, file in (("agents", "AGENTS.md"), ("index", "index.md")):
        workspace = tmp_path / name / "workspace"
        workspace.mkdir(parents=True)
        (workspace / file).write_text("Fit documentation.\n", encoding="utf-8")
    helpers = tuple(Helper(name, tmp_path / name) for name in ("agents", "index"))
    out = tmp_path / "out"
    run = Run([task], [Agent("claude-code", "m")], Route("litellm", None, None), "host", 3, out,
              runner=execute, helpers=helpers)
    data = save_artifact("agent_run", run.execute(), out / "agent-run.json")
    assert seen == [set(), {"AGENTS.md"}, {"index.md"}] * 3
    assert data["helpers"]["status"] == "PASS"
    assert [row["effect"] for row in data["helpers"]["comparisons"]] == pytest.approx([1.0, 1.0])


@pytest.mark.parametrize(("name", "command", "file", "fragment"), [
    ("claude-code", "claude", "claude-mcp.json",
     '{"mcpServers":{"docs":{"url":"https://example.org/mcp",'
     '"headers":{"Authorization":"Bearer ${DOCS_CREDENTIAL:-unused}"}}}}'),
    ("codex", "codex", "codex-mcp.toml",
     '[mcp_servers.docs]\nurl="https://example.org/mcp"\nbearer_token_env_var="DOCS_CREDENTIAL"\n'),
])
def test_helper_credentials_reach_only_the_treated_agent(tmp_path, monkeypatch, name, command, file, fragment):
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "fake-model-key")
    monkeypatch.setenv("DOCS_CREDENTIAL", "fake-docs-value")
    monkeypatch.setenv("UNREQUESTED", "fake-unrequested-value")
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    helper_dir = tmp_path / "helper"
    helper_dir.mkdir()
    (helper_dir / file).write_text(fragment, encoding="utf-8")
    task = TaskSpec("fit", task_dir, "Fit data", {"usage_group": "Core", "source": "synthetic"},
                    {"host_command": ["{python}", "{task_path}/check.py"]})
    controls = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": task_control_digest(task_dir)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: controls)
    agent_values = []

    def execute(argv, *, env, **kwargs):
        child = env.resolve()
        assert "UNREQUESTED" not in child
        if argv[0] == command:
            agent_values.append(child.get("DOCS_CREDENTIAL"))
            if len(agent_values) == 1:
                (helper_dir / file).write_text("temporarily malformed", encoding="utf-8")
            if command == "claude":
                payload = [{"type": "result", "result": "fake-docs-value\nDONE"}]
            else:
                payload = [{"type": "item.completed", "item": {"type": "agent_message", "text": "fake-docs-value\nDONE"}}]
        else:
            assert "DOCS_CREDENTIAL" not in child
            payload = [{"correct": True, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS}]
        return process.Completed(tuple(argv), 0, "\n".join(map(json.dumps, payload)).encode(), b"")

    out = tmp_path / "out"
    run = Run([task], [Agent(name, "m")], Route("litellm", None, None), "host", 1, out,
              runner=execute, helpers=(Helper("docs", helper_dir),))
    result = run.execute()
    assert agent_values == [None, "fake-docs-value"]
    assert len(result["sessions"]) == 2
    assert "fake-docs-value" not in (out / result["sessions"][1]["transcript"]).read_text(encoding="utf-8")


def _cli_task(path):
    path.mkdir()
    (path / "instruction.md").write_text("Run a fit", encoding="utf-8")
    (path / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n',
        encoding="utf-8",
    )
    (path / "checker.py").write_text("", encoding="utf-8")
    return path


@pytest.mark.parametrize("names, arms, mode, valid, expected", [
    (["docs"], "base", "host", True, "--helper needs --arms base,assets"),
    (["docs"], "base,assets", "docker", True, "--helper needs --mode host"),
    (["base"], "base,assets", "host", True, "reserved name base"),
    (["docs", "docs"], "base,assets", "host", True, "helper names must be unique"),
    (["docs"], "base,assets", "host", False, "expected workspace/"),
])
def test_cli_rejects_invalid_helper_inputs_before_controls(tmp_path, monkeypatch, capsys, names, arms, mode, valid, expected):
    from dokimi.agent_run import runner

    helper = tmp_path / "helper"
    helper.mkdir()
    if valid:
        (helper / "claude-mcp.json").write_text('{"mcpServers":{"docs":{"url":"https://example.org/mcp"}}}',
                                               encoding="utf-8")
    task = _cli_task(tmp_path / "task")
    output = tmp_path / "runs"
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: pytest.fail("controls ran"))
    helper_args = [arg for name in names for arg in ("--helper", f"{name}={helper}")]
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                     "--arms", arms, "--mode", mode, "--out-dir", str(output), "--json", *helper_args])

    with pytest.raises(SystemExit, match="2"):
        cli.main()

    assert not output.exists()
    assert expected in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize(("agent", "route", "file", "variable"), [
    ("claude-code", "litellm", "claude-mcp.json", "ANTHROPIC_AUTH_TOKEN"),
    ("claude-code", "bedrock", "claude-mcp.json", "AWS_BEARER_TOKEN_BEDROCK"),
    ("codex", "litellm", "codex-mcp.toml", "DOKIMI_AGENT_ROUTE_KEY"),
])
@pytest.mark.parametrize("same_value", [False, True])
def test_cli_checks_helper_credential_against_model_route(
    tmp_path, monkeypatch, capsys, agent, route, file, variable, same_value,
):
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv(variable, "fake-docs-value")
    monkeypatch.setenv("MODEL_KEY", "fake-docs-value" if same_value else "fake-model-value")
    task = _cli_task(tmp_path / "task")
    helper = tmp_path / "helper"
    helper.mkdir()
    if agent == "claude-code":
        snippet = json.dumps({"mcpServers": {"docs": {"url": "https://example.org/mcp",
                             "headers": {"Authorization": f"Bearer ${{{variable}}}"}}}})
    else:
        snippet = f'[mcp_servers.docs]\nurl="https://example.org/mcp"\nbearer_token_env_var="{variable}"\n'
    (helper / file).write_text(snippet, encoding="utf-8")
    output = tmp_path / "runs"

    def controls_started(*args, **kwargs):
        if not same_value:
            pytest.fail("checker controls started after a credential collision")
        return {"tasks": [{"task": task.name, "status": "FAIL", "reason": "checker controls ran"}]}

    monkeypatch.setattr(runner, "check_controls", controls_started)
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", f"{agent}=m",
                                     "--route", route, "--key-env", "MODEL_KEY", "--arms", "base,assets",
                                     "--helper", f"docs={helper}", "--out-dir", str(output), "--json"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    if same_value:
        assert exc.value.code == 1
        assert doc["data"]["controls"]["tasks"][0]["reason"] == "checker controls ran"
        return

    assert exc.value.code == 2
    message = doc["error"]["message"]
    assert file in message and variable in message and "model route" in message
    assert "fake-docs-value" not in captured.out + captured.err
    assert "fake-model-value" not in captured.out + captured.err
    assert not output.exists()


def test_helper_session_refuses_overwritten_isolated_environment(tmp_path, monkeypatch):
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "fake-model-value")
    monkeypatch.setenv("HOME", "fake-docs-value")
    task_dir = _cli_task(tmp_path / "task")
    task = TaskSpec("fit", task_dir, "Fit data", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}/checker.py"]})
    helper = tmp_path / "helper"
    helper.mkdir()
    (helper / "claude-mcp.json").write_text(json.dumps({"mcpServers": {"docs": {
        "url": "https://example.org/mcp", "headers": {"Authorization": "Bearer ${HOME}"},
    }}}), encoding="utf-8")
    controls = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": task_control_digest(task_dir)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: controls)

    def execute(argv, *, env, **kwargs):
        assert "--mcp-config" not in argv
        return process.Completed(tuple(argv), 1, b"", b"authentication failed")

    run = Run([task], [Agent("claude-code", "m")], Route("litellm", None, None), "host", 1, tmp_path / "out",
              runner=execute, helpers=(Helper("docs", helper),))
    treated = run.execute()["sessions"][1]
    assert treated["verdict"] == "INCONCLUSIVE"
    assert "session environment: HOME" in treated["reason"]
    assert "fake-docs-value" not in treated["reason"]


def test_cli_failed_helper_gate_exits_one_with_the_report(tmp_path, monkeypatch, capsys):
    from dokimi.agent_run import runner

    monkeypatch.setattr(runner, "check_controls", lambda tasks, *args, **kwargs: {
        "tasks": [{"task": tasks[0].name, "status": "PASS"}],
    })

    def session(self, task, agent, rep, adapter, session_id, control, helper=None):
        return {"task": task.name, "agent": agent.name, "model": agent.model, "group": "Core", "repeat": rep,
                "arm": helper.name if helper else "base", "points": 89 if helper else 90, "verdict": "PASS",
                "claimed": True, "false_success": False, "transcript": None}

    task = _cli_task(tmp_path / "task")
    helper = tmp_path / "helper"
    (helper / "workspace").mkdir(parents=True)
    (helper / "workspace/AGENTS.md").write_text("Use the docs.\n", encoding="utf-8")
    out = tmp_path / "runs"
    monkeypatch.setattr(runner.Run, "session", session)
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                     "--arms", "base,assets", "--helper", f"docs={helper}", "--out-dir", str(out), "--json"])

    with pytest.raises(SystemExit, match="1"):
        cli.main()

    result = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert result["helpers"]["status"] == "FAIL"
    assert result["helpers"]["comparisons"][0]["effect"] == pytest.approx(-0.1)
    assert json.loads(capsys.readouterr().out)["verdict"] == "fail"
