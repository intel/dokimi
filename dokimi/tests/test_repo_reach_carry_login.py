# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--carry-login``: an isolated probe may use the operator's sign-in, and nothing else of theirs (no LLM).

A Codex sign-in lives in ``$CODEX_HOME/auth.json``; the probe's CODEX_HOME is fresh per run, so without the flag a
signed-in Codex has no bearer (401). With it, only that file is copied; config, skills and memory stay behind, and the
run's ``harness.isolation`` says so. For Claude Code the login is ``CLAUDE_CODE_OAUTH_TOKEN``, forwarded.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
import yaml

from dokimi.artifacts import validate_artifact
from dokimi.cli import build_parser
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.login_carry import CARRIED, ISOLATED, LoginError, copy_login, with_login
from dokimi.repos.reach import run_reach
from tests.cli_refusal import refusal
from tests.test_repo_reach import _profile, _repo

LOGIN = '{"tokens": {"access_token": "fake"}}'


def _operator_home(root: Path) -> Path:
    """An operator CODEX_HOME holding a login and everything a run must not see."""
    home = root / "operator-codex"
    (home / "skills" / "mine").mkdir(parents=True)
    (home / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\n---\n", encoding="utf-8")
    (home / "memories").mkdir()
    (home / "auth.json").write_text(LOGIN, encoding="utf-8")
    (home / "config.toml").write_text('model = "operator-model"\n', encoding="utf-8")
    (home / "AGENTS.md").write_text("# operator guidance\n", encoding="utf-8")
    return home


def test_carry_login_copies_the_auth_file_alone(tmp_path):
    home = _operator_home(tmp_path)
    profile = with_login(load_profile("codex"), {"CODEX_HOME": str(home)})
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    assert copy_login(profile, run_home, {"CODEX_HOME": str(home)}) == ["auth.json"]
    assert sorted(p.name for p in run_home.iterdir()) == ["auth.json"]
    assert (run_home / "auth.json").read_text(encoding="utf-8") == LOGIN
    if os.name == "posix":
        assert stat.S_IMODE((run_home / "auth.json").stat().st_mode) == 0o600
    assert profile.isolation == {"login": "carried", "note": CARRIED, "files": ["auth.json"], "env": []}
    assert (home / "auth.json").read_text(encoding="utf-8") == LOGIN  # the operator's file is untouched


def test_write_config_carries_the_login_with_the_profile_config_files(tmp_path, monkeypatch):
    home = _operator_home(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(home))
    profile = with_login(load_profile(_profile(tmp_path, config_dir_env="CODEX_HOME",
                                                config_files={"provider.toml": "dir={config_dir}"})))
    run_home = tmp_path / "run-home"
    profile.write_config(run_home, {"config_dir": "/c", "support_dir": "/s"})
    assert sorted(p.name for p in run_home.iterdir()) == ["auth.json", "provider.toml"]


def test_the_login_is_found_under_home_when_codex_home_is_unset(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "auth.json").write_text(LOGIN, encoding="utf-8")
    environ = {"HOME": str(tmp_path)}
    profile = with_login(load_profile("codex"), environ)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    assert copy_login(profile, run_home, environ) == ["auth.json"]


def test_default_stays_isolated(tmp_path):
    home = _operator_home(tmp_path)
    profile = load_profile("codex")
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    assert copy_login(profile, run_home, {"CODEX_HOME": str(home)}) == []
    assert list(run_home.iterdir()) == []
    assert profile.isolation["login"] == "isolated"
    assert profile.isolation["note"] == ISOLATED
    assert "no login" not in ISOLATED  # a default run still gets the profile's env_allow credentials


def test_a_missing_login_is_refused_before_any_run(tmp_path):
    with pytest.raises(LoginError, match="no codex login at"):
        with_login(load_profile("codex"), {"CODEX_HOME": str(tmp_path / "empty")})
    with pytest.raises(LoginError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        with_login(load_profile("claude-code"), {})
    with pytest.raises(LoginError, match="no known login"):
        with_login(load_profile(_profile(tmp_path)), {})


def test_claude_code_carries_the_oauth_token_and_no_config(tmp_path):
    profile = with_login(load_profile("claude-code"), {"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    env = profile.env(tmp_path / "cfg").resolve({"CLAUDE_CODE_OAUTH_TOKEN": "t", "PATH": "/usr/bin"})
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "t"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "cfg")  # the config dir is still the run's own
    run_cfg = tmp_path / "cfg"
    profile.write_config(run_cfg, {"config_dir": "/c", "support_dir": "/s"})
    assert sorted(p.name for p in run_cfg.iterdir()) == sorted(profile.config_files)  # no file of the operator's
    assert profile.isolation == {"login": "carried", "note": CARRIED, "files": [],
                                 "env": ["CLAUDE_CODE_OAUTH_TOKEN"]}


SEES = r'''
import json, os, runpy, sys
from pathlib import Path
home = Path(os.environ["CODEX_HOME"])
if sys.argv[1:] != ["--version"]:
    with open(os.environ["SEEN_LOG"], "a") as out:
        out.write(json.dumps(sorted(p.name for p in home.iterdir())) + "\n")
runpy.run_path(os.environ["FAKE_SCRIPT"], run_name="__main__")
'''


def test_a_carried_run_sees_the_login_alone_and_records_it(tmp_path, monkeypatch):
    home = _operator_home(tmp_path)
    fake = _profile(tmp_path)  # writes the fake harness beside it
    wrapper = tmp_path / "sees.py"
    wrapper.write_text(SEES, encoding="utf-8")
    raw = yaml.safe_load(fake.read_text(encoding="utf-8"))
    raw.update(config_dir_env="CODEX_HOME", env_set={"FAKE_CONFIG_DIR": "set"},
               env_allow=[*raw["env_allow"], "SEEN_LOG", "FAKE_SCRIPT"],
               version_cmd=["{bin}", str(wrapper), "--version"],
               invoke=["{bin}", str(wrapper), *raw["invoke"][2:]])
    (tmp_path / "codexish.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("SEEN_LOG", str(tmp_path / "seen.jsonl"))
    monkeypatch.setenv("FAKE_SCRIPT", str(tmp_path / "fake_harness.py"))
    monkeypatch.setenv("FAKE_MODE", "ok")
    root = _repo(tmp_path)
    tree = WorkTree(root)
    work = tmp_path / "work"
    work.mkdir()
    payload = run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
                        profile=with_login(load_profile(tmp_path / "codexish.yaml")), model="m",
                        out_dir=tmp_path / "out", work_dir=work, salt="s", kinds=("root",))
    seen = [json.loads(line) for line in (tmp_path / "seen.jsonl").read_text(encoding="utf-8").splitlines()]
    assert seen and all(names == ["auth.json"] for names in seen)
    assert payload["harness"]["isolation"]["note"] == CARRIED
    assert not any(s["error"] for s in payload["scenarios"])
    validate_artifact("guidance_reach", {**payload, "schema_version": "guidance_reach.v1"})


def test_cli_flag_is_opt_in_and_refused_with_from(tmp_path, capsys):
    args = build_parser().parse_args(["repo", "reach", ".", "--model", "m"])
    assert args.carry_login is False
    args = build_parser().parse_args(["repo", "skill-reach", "--model", "m", "--carry-login"])
    assert args.carry_login is True
    saved = tmp_path / "reach.json"
    saved.write_text("{}", encoding="utf-8")
    args = build_parser().parse_args(["repo", "reach", ".", "--from", str(saved), "--carry-login"])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2 and "--carry-login" in capsys.readouterr().err


def test_cli_refuses_a_missing_login_as_a_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty"))
    root = _repo(tmp_path)
    args = build_parser().parse_args(["repo", "reach", str(root), "--manifest", "evals/repo-eval.yaml",
                                      "--harness", "codex", "--model", "m", "--carry-login", "--dry-run"])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2 and "no codex login" in capsys.readouterr().err
