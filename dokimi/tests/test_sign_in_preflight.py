# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The sign-in preflight (dokimi.repos.sign_in): a harness that is not signed in inside the isolated run
stops the run after one call, with one message and exit 2, instead of erroring in every scenario."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from dokimi import process
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import ProfileError, load_profile
from dokimi.repos.reach import run_reach
from dokimi.repos.sign_in import NotSignedIn, check_signed_in, checked_version, credential_names

# What Claude Code prints with no credential (a trace of a real "Not logged in" run, trimmed).
LOGGED_OUT = "\n".join(json.dumps(e) for e in (
    {"type": "system", "subtype": "init", "model": "m", "cwd": "."},
    {"type": "assistant", "error": "authentication_failed",
     "message": {"content": [{"type": "text", "text": "Not logged in · Please run /login"}]}},
    {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "total_cost_usd": 0,
     "result": "Not logged in · Please run /login"},
))
SIGNED_IN = "\n".join(json.dumps(e) for e in (
    {"type": "system", "subtype": "init", "model": "m", "cwd": "."},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "ok"},
))

# Prints its version, or one trace per call; every call but --version is logged to $FAKE_LOG.
FAKE = r'''
import json, os, sys
if "--version" in sys.argv:
    print("fake 1.2.3"); sys.exit(0)
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.environ["FAKE_LOG"] + ".ctx", "a") as f:  # where it ran, and whether its config file was there
    f.write(json.dumps([os.getcwd(), os.path.exists(os.path.join(os.environ.get("FAKE_CONFIG_DIR", ""), "config.toml"))]) + "\n")
sys.stdout.write(open(os.environ["FAKE_OUT"]).read())
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''


def _profile(tmp_path: Path) -> Path:
    script = tmp_path / "fake_agent.py"
    script.write_text(FAKE, encoding="utf-8")
    raw = {
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", str(script), "--version"],
        "invoke": ["{bin}", str(script), "-p", "{prompt}", "--model", "{model}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]},
        "config_dir_env": "FAKE_CONFIG_DIR",
        "env_allow": ["PATH", "FAKE_LOG", "FAKE_OUT", "FAKE_RC", "FAKE_API_KEY", "FAKE_OAUTH_TOKEN"],
        "trace": "claude-stream-json", "guidance": {"names": ["CLAUDE.md"]},
    }
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _fake(tmp_path: Path, monkeypatch, out: str, rc: int = 0) -> Path:
    (tmp_path / "out.txt").write_text(out, encoding="utf-8")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_OUT", str(tmp_path / "out.txt"))
    monkeypatch.setenv("FAKE_RC", str(rc))
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    return log


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _repo(tmp_path: Path) -> WorkTree:
    root = tmp_path / "repo"
    (root / "evals" / "tasks").mkdir(parents=True)
    (root / "CLAUDE.md").write_text("# root\n", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "CLAUDE.md").write_text("# sub\n", encoding="utf-8")
    (root / "evals" / "repo-eval.yaml").write_text(yaml.safe_dump({
        "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals",
        "guidance": {"globs": ["**/CLAUDE.md"]}, "tasks": "evals/tasks",
        "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}}), encoding="utf-8")
    return WorkTree(root)


def test_a_logged_out_harness_stops_reach_after_one_call(tmp_path, monkeypatch):
    log = _fake(tmp_path, monkeypatch, LOGGED_OUT, rc=1)
    tree = _repo(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(NotSignedIn) as raised:
        run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
                  profile=load_profile(_profile(tmp_path)), model="m", out_dir=tmp_path / "out",
                  work_dir=work, salt="s")
    calls = _calls(log)
    assert len(calls) == 1  # the preflight, and no scenario
    assert calls[0][calls[0].index("--tools") + 1] == ""  # a zero-tool call
    message = str(raised.value)
    assert "fake is not signed in inside the isolated run" in message
    assert "set FAKE_API_KEY or FAKE_OAUTH_TOKEN" in message
    assert "DOKIMI_NO_PREFLIGHT=1" in message
    assert not (tmp_path / "out" / "traces").exists()  # nothing written for a run that did not start


def test_a_signed_in_harness_passes_and_the_run_goes_on(tmp_path, monkeypatch):
    log = _fake(tmp_path, monkeypatch, SIGNED_IN)
    profile = load_profile(_profile(tmp_path))
    cfg = tmp_path / "cfg"
    assert checked_version(profile, profile.env(cfg), "m", config_dir=cfg, cwd=tmp_path) == "1.2.3"
    assert len(_calls(log)) == 1


def test_the_preflight_sees_the_profiles_config_files_and_runs_in_the_workspace(tmp_path, monkeypatch):
    log = _fake(tmp_path, monkeypatch, SIGNED_IN)
    raw = yaml.safe_load(_profile(tmp_path).read_text(encoding="utf-8"))
    raw["config_files"] = {"config.toml": "dir = {config_dir}\n"}
    path = tmp_path / "with_config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    profile = load_profile(path)
    cfg, workspace = tmp_path / "cfg", tmp_path / "ws"
    workspace.mkdir()
    checked_version(profile, profile.env(cfg), "m", config_dir=cfg, cwd=workspace)
    (ran_in, configured), = [json.loads(line) for line in Path(str(log) + ".ctx").read_text().splitlines()]
    assert Path(ran_in).resolve() == workspace.resolve() and configured  # configured, and not in the caller's directory
    assert (cfg / "config.toml").read_text(encoding="utf-8") == f"dir = {cfg.as_posix()}\n"


@pytest.mark.parametrize("out, rc", [
    ('{"type": "result", "is_error": true, "result": "API Error: 529 overloaded"}', 1),  # not a sign-in problem
    ('{"type": "result", "is_error": true, "result": "usage limit reached"}', 1),
    ("", 3),  # a crash with no output
])
def test_a_failure_that_is_not_a_sign_in_lets_the_run_go_on(tmp_path, monkeypatch, out, rc):
    log = _fake(tmp_path, monkeypatch, out, rc=rc)
    profile = load_profile(_profile(tmp_path))
    check_signed_in(profile, profile.env(tmp_path / "cfg"), "m")
    assert len(_calls(log)) == 1


def test_the_check_is_skipped_with_the_env_switch(tmp_path, monkeypatch):
    log = _fake(tmp_path, monkeypatch, LOGGED_OUT, rc=1)
    monkeypatch.setenv("DOKIMI_NO_PREFLIGHT", "1")
    profile = load_profile(_profile(tmp_path))
    check_signed_in(profile, profile.env(tmp_path / "cfg"), "m")
    assert _calls(log) == []


def test_codex_style_stderr_and_a_timeout(monkeypatch):
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    profile = load_profile("codex")

    def unauthorized(argv, **kwargs):
        return process.Completed(tuple(argv), 1, b"", b"ERROR: unexpected status 401 Unauthorized: Missing bearer")

    with pytest.raises(NotSignedIn, match="set CODEX_API_KEY"):
        check_signed_in(profile, process.Env.only(()), "gpt-x", runner=unauthorized)

    def hangs(argv, **kwargs):
        return process.Completed(tuple(argv), process.TIMEOUT_RC, timed_out=True)

    check_signed_in(profile, process.Env.only(()), "gpt-x", runner=hangs)  # no verdict: the run goes on


@pytest.mark.parametrize("cost", [0.03, None])
def test_timed_out_preflight_keeps_captured_cost_without_refusing_sign_in(monkeypatch, cost):
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    profile = load_profile("claude-code")
    result = {"type": "result", "result": "Not logged in", "is_error": True, "total_cost_usd": cost}
    charges = []

    def hangs(argv, **_kwargs):
        return process.Completed(tuple(argv), process.TIMEOUT_RC, json.dumps(result).encode(), timed_out=True)

    check_signed_in(profile, process.Env.only(()), "m", runner=hangs, on_cost=charges.append)
    assert charges == [cost]


def test_not_signed_in_is_a_profile_error_and_names_the_builtin_credentials():
    assert issubclass(NotSignedIn, ProfileError)
    assert "ANTHROPIC_API_KEY" in credential_names(load_profile("claude-code"))
    assert "PATH" not in credential_names(load_profile("claude-code"))


def test_repo_reach_exits_2_on_a_logged_out_harness(tmp_path, monkeypatch):
    import os
    import subprocess

    log = _fake(tmp_path, monkeypatch, LOGGED_OUT, rc=1)
    tree = _repo(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    proc = subprocess.run(
        [sys.executable, "-m", "dokimi", "repo", "reach", str(tree.root), "--manifest", "evals/repo-eval.yaml",
         "--harness", str(_profile(tmp_path)), "--model", "m", "--out-dir", str(tmp_path / "out"),
         "--work-dir", str(work)],
        capture_output=True, text=True, env=dict(os.environ), timeout=120, check=False)
    assert proc.returncode == 2, proc.stderr
    assert "not signed in inside the isolated run" in proc.stderr
    assert len(_calls(log)) == 1


# --- repo run: the check in the agent's container; arms run: the CLI provider's auth status ---


class _ContainerRunner:
    """Writes the agent's stdout as a container run would, and keeps every spec."""

    def __init__(self, stdout: str, rc: int = 1, timed_out: bool = False):
        self.stdout, self.rc, self.timed_out, self.specs = stdout, rc, timed_out, []

    def run(self, spec, *, stdout, stderr, timeout_s):
        from dokimi.repos.container import ContainerResult

        self.specs.append(spec)
        stdout.write_text(self.stdout, encoding="utf-8")
        stderr.write_text("", encoding="utf-8")
        return ContainerResult(returncode=self.rc, timed_out=self.timed_out, wall_s=0.1)


def _container_case(tmp_path, monkeypatch, stdout: str, rc: int = 1, timed_out: bool = False):
    from types import SimpleNamespace

    from dokimi.repos import runner as repo_runner

    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    harness = tmp_path / "claude"
    harness.write_text("", encoding="utf-8")
    fake = _ContainerRunner(stdout, rc, timed_out)
    ctx = SimpleNamespace(image="img", runner=fake)
    monkeypatch.setattr(repo_runner, "agent_layout", lambda ctx, run_dir, task: ([], {"HOME": "/eval/run/home"}))
    monkeypatch.setattr(repo_runner, "agent_network", lambda opts, ctx, task: "bridge")
    opts = SimpleNamespace(profile=load_profile("claude-code"), model="haiku", harness_bin=harness, timeout_s=300,
                           egress_proxy=False)
    return ctx, opts, fake


def test_repo_run_checks_the_sign_in_in_the_agents_container(tmp_path, monkeypatch):
    from dokimi.repos.sign_in import check_container_signed_in

    ctx, opts, fake = _container_case(tmp_path, monkeypatch, LOGGED_OUT)
    with pytest.raises(NotSignedIn, match="inside the agent's container"):
        check_container_signed_in(ctx, opts, object(), tmp_path / "_eval")
    (spec,) = fake.specs
    assert spec.network == "bridge" and "ANTHROPIC_API_KEY" in spec.pass_env  # the cells' route and credential
    assert spec.argv[spec.argv.index("--tools") + 1] == ""


def test_repo_run_goes_on_when_signed_in_or_with_no_task(tmp_path, monkeypatch):
    from dokimi.repos.sign_in import check_container_signed_in

    ctx, opts, fake = _container_case(tmp_path, monkeypatch, SIGNED_IN, rc=0)
    check_container_signed_in(ctx, opts, object(), tmp_path / "_eval")
    check_container_signed_in(ctx, opts, None, tmp_path / "_eval")  # every task a suite gap: nothing to check
    assert len(fake.specs) == 1


@pytest.mark.parametrize(("priced", "rc", "timed_out", "charged"), [
    (True, 0, False, 0.04),
    (False, 0, False, 0.05),  # no price: counted at its budget, as a cell is
    (True, -9, True, 0.04),  # killed after its result line: the reported price still counts
    (False, -9, True, 0.05),
])
def test_repo_run_counts_the_preflight_charge_or_its_budget(tmp_path, monkeypatch, priced, rc, timed_out, charged):
    from dokimi.repos.sign_in import check_container_signed_in

    result = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "ok"}
    stdout = "\n".join(json.dumps(e) for e in (
        {"type": "system", "subtype": "init", "model": "m", "cwd": "."},
        {**result, "total_cost_usd": 0.04} if priced else result,
    ))
    ctx, opts, _ = _container_case(tmp_path, monkeypatch, stdout, rc=rc, timed_out=timed_out)
    assert check_container_signed_in(ctx, opts, object(), tmp_path / "_eval") == pytest.approx(charged)


def test_arms_run_refuses_a_cli_provider_that_is_not_signed_in(monkeypatch):
    from dokimi.llm_cli import AuthStatus, NotSignedInError, check_signed_in

    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    asked: list[str] = []

    def detect(provider):
        asked.append(provider)
        return AuthStatus(provider, "claude", installed=True, authenticated=provider != "claude-cli",
                          hint="claude setup-token")

    with pytest.raises(NotSignedInError, match="claude-cli is not signed in.*claude setup-token"):
        check_signed_in(("claude-cli", "openai", "claude-cli"), detect)
    assert asked == ["claude-cli"]  # an API provider has no login to check; each CLI is asked once
    check_signed_in(("codex-cli",), detect)  # signed in
    check_signed_in(("claude-cli",), lambda p: AuthStatus(p, "claude", installed=True))  # cannot tell: passes


def test_no_preflight_flag_on_the_paid_commands(monkeypatch):
    import os

    from dokimi.cli import build_parser
    from dokimi.repos.sign_in import apply_flag

    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    import argparse

    def leaf(path):
        parser = build_parser()
        for name in path:
            sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
            parser = sub.choices[name]
        return parser

    for path in (("repo", "reach"), ("repo", "skill-reach"), ("repo", "run"), ("arms", "run"), ("arms", "matrix-run")):
        assert "--no-preflight" in leaf(path)._option_string_actions, path
    args = argparse.Namespace(no_preflight=True)
    apply_flag(args)
    assert os.environ["DOKIMI_NO_PREFLIGHT"] == "1"


def test_host_only_names_are_never_passed_into_the_agent_container(monkeypatch):
    from dataclasses import replace

    from dokimi.repos.agent_env import add_harness_env
    profile = replace(load_profile("claude-code"), env_allow=("PATH", "HOME", "SYSTEMROOT", "MY_KEY"), env_set={})
    for name in ("PATH", "HOME", "SYSTEMROOT", "MY_KEY"):
        monkeypatch.setenv(name, f"host-{name}")
    env: dict[str, str] = {}
    assert add_harness_env(profile, env, "/cfg") == ("MY_KEY",)  # by name only, and never the host's PATH or HOME
    assert not {"PATH", "HOME", "SYSTEMROOT", "MY_KEY"} & set(env)
    assert env[profile.config_dir_env] == "/cfg"


# --- repo run: the check waits for a cell that can run, and its charge counts against the batch ---

from tests.test_repo_arms import _run, setup, toy  # noqa: E402,F401  (fixtures)


@pytest.fixture
def container_checks(monkeypatch):
    calls: list[str] = []

    def check(ctx, opts, task, work):
        calls.append(task.id)
        return 0.04

    monkeypatch.setattr("dokimi.commands.repo_run.check_container_signed_in", check)
    return calls


def test_repo_run_checks_the_sign_in_once_and_only_when_a_cell_is_left_to_run(setup, container_checks):  # noqa: F811
    _run(setup, "guidance:raw")
    assert container_checks == ["fix_add"]
    spent = json.loads((setup["out"] / "b1" / "_eval" / "spend.json").read_text())["spent_usd"]
    assert spent >= 0.04  # the call is charged to the batch
    _run(setup, "guidance:raw")  # every cell is already done: nothing to run, so no call
    assert container_checks == ["fix_add"]


def test_repo_run_refuses_a_repeated_model_before_the_sign_in_call(setup, container_checks, capsys):  # noqa: F811
    from dokimi.cli import build_parser

    argv = ["repo", "run", f"{setup['root']}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
            str(setup["profile"]), "--bin", str(setup["exe"]), "--model", "m-1", "--model", "m-1", "--name", "b2",
            "--out", str(setup["out"]), "--cache-root", str(setup["out"] / "caches"), "--agent-network", "host",
            "--task", "fix_add", "--arm", "guidance:raw"]
    args = build_parser().parse_args(argv)
    with pytest.raises(SystemExit):
        args.func(args)
    assert container_checks == []


def test_arms_run_prints_the_sign_in_refusal_without_a_cannot_build_prefix(tmp_path, monkeypatch, capsys):
    from dokimi import cli
    from dokimi.llm_cli import AuthStatus

    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    monkeypatch.setattr("dokimi.llm_cli.detect", lambda p: AuthStatus(p, "claude", installed=True,
                                                                       authenticated=False, hint="claude login"))
    questions = tmp_path / "q.json"
    questions.write_text(json.dumps([{"id": "q1", "question": "what?"}]), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "arms", "run", "--product", "p", "--questions", str(questions),
                                     "--arm", "baseline", "--model", "claude-cli/sonnet",
                                     "--out", str(tmp_path / "a.json")])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    err = capsys.readouterr().err
    assert stop.value.code == 2 and "claude-cli is not signed in" in err and "cannot build" not in err


def test_a_status_probe_that_times_out_is_unknown_not_signed_out():
    from dokimi import process
    from dokimi.llm_cli import detect

    def runner(argv, **kwargs):
        timed_out = "status" in argv
        return process.Completed(argv=tuple(argv), returncode=process.TIMEOUT_RC if timed_out else 0,
                                 stdout_bytes=b"" if timed_out else b"codex 1.0", timed_out=timed_out)

    assert detect("codex-cli", runner).authenticated is None
