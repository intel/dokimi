# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo run --carry-login` with a fake runner and a fake harness: the agent's config dir holds the operator's
login file alone while it runs, the kept cell dir does not keep it, and meta.json records it. No docker, no LLM."""

from __future__ import annotations

import json

import pytest
import yaml

from dokimi.cli import build_parser
from dokimi.repos.login_carry import CARRIED
from repo_eval_fixture import PROFILE, FakeRunner, fake_harness, make_repo
from tests.cli_refusal import refusal

LOGIN = '{"tokens": {"access_token": "fake"}}'


class _Seeing(FakeRunner):
    """A FakeRunner that notes what the agent's config dir holds when the agent starts."""

    def __init__(self):
        super().__init__()
        self.seen: list[list[str]] = []

    def run(self, spec, *, stdout, stderr, timeout_s):
        config = [m.host for m in spec.mounts if m.container.endswith("/config")]
        if config and spec.argv[:2] != ["sh", "-c"]:
            self.seen.append(sorted(p.name for p in config[0].iterdir()))
        return super().run(spec, stdout=stdout, stderr=stderr, timeout_s=timeout_s)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root, _ = make_repo(tmp_path)
    exe, _ = fake_harness(tmp_path)
    profile = tmp_path / "codexish.yaml"  # the fake harness, with Codex's config dir variable
    profile.write_text(yaml.safe_dump({**PROFILE, "config_dir_env": "CODEX_HOME",
                                       "env_set": {"FAKE_CONFIG_DIR": "set"}}), encoding="utf-8")
    runner = _Seeing()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    home = tmp_path / "operator-codex"
    (home / "skills").mkdir(parents=True)
    (home / "auth.json").write_text(LOGIN, encoding="utf-8")
    (home / "config.toml").write_text('model = "operator"\n', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    return {"root": root, "exe": exe, "profile": profile, "runner": runner, "out": tmp_path / "runs", "home": home}


def _run(s, *extra):
    argv = ["repo", "run", f"{s['root']}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
            str(s["profile"]), "--bin", str(s["exe"]), "--model", "m-1", "--name", "b1", "--out", str(s["out"]),
            "--cache-root", str(s["out"] / "caches"), "--agent-network", "host", "--task", "fix_add", "--arm", "guidance:none", *extra]
    args = build_parser().parse_args(argv)
    args.func(args)


def test_a_carried_cell_sees_the_login_alone_and_keeps_no_copy(setup):
    _run(setup, "--carry-login")
    assert setup["runner"].seen and all(names == ["auth.json", "settings.json"] for names in setup["runner"].seen)
    cells = [p.parent for p in (setup["out"] / "b1").glob("*/result.json")]
    assert cells
    for rd in cells:
        assert not (rd / "config" / "auth.json").exists()  # the batch keeps the cell, not the login
        meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
        assert meta["isolation"]["login"] == "carried" and meta["isolation"]["note"] == CARRIED
    assert (setup["home"] / "auth.json").read_text(encoding="utf-8") == LOGIN


def test_the_default_run_carries_nothing(setup):
    _run(setup)
    assert setup["runner"].seen and all(names == ["settings.json"] for names in setup["runner"].seen)
    rd = next((setup["out"] / "b1").glob("*/result.json")).parent
    assert json.loads((rd / "meta.json").read_text(encoding="utf-8"))["isolation"]["login"] == "isolated"


def test_a_missing_login_is_a_usage_error_before_any_cell(setup, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(setup["home"] / "nowhere"))
    with refusal() as exc:
        _run(setup, "--carry-login")
    assert exc.code == 2 and "no fake login" in capsys.readouterr().err
    assert not setup["runner"].seen


def test_a_carried_token_is_passed_by_name_never_by_value(setup, monkeypatch):
    profile = setup["profile"]
    profile.write_text(yaml.safe_dump({**PROFILE, "config_dir_env": "CLAUDE_CONFIG_DIR",
                                       "env_set": {"FAKE_CONFIG_DIR": "set"}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-token")
    _run(setup, "--carry-login")
    agents = [s for s in setup["runner"].specs if "-agent-" in (s.name or "")]
    assert agents
    for spec in agents:
        assert "CLAUDE_CODE_OAUTH_TOKEN" in spec.pass_env
        assert "secret-token" not in json.dumps(spec.env)


def test_a_setup_that_fails_after_the_copy_keeps_no_login(setup, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("setup failed after the login was copied")

    monkeypatch.setattr("dokimi.repos.runner.run_context.config_digests", boom)
    try:
        _run(setup, "--carry-login")
    except (OSError, SystemExit):
        pass
    assert list((setup["out"] / "b1").rglob("auth.json")) == []
    assert not setup["runner"].seen  # the agent never started: the copy was made and then dropped
