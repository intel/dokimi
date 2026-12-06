# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--carry-login`` cleanup: the sign-in preflights, a link planted in the config dir, a profile's env_set, and a
write-back that fails after the agent ran (no LLM)."""

from __future__ import annotations

import json
import os

import pytest

from dokimi.repos.harness_profile import load_profile
from dokimi.repos.login_carry import LoginError, copy_login, drop_login, with_login
from dokimi.repos.sign_in import NotSignedIn, check_container_signed_in, checked_version
from tests.test_carry_login_hardening import LOGIN, _codex_home
from tests.test_repo_run_carry_login import _run, setup  # noqa: F401
from tests.test_sign_in_preflight import LOGGED_OUT, _container_case


def _carried(tmp_path):
    home = _codex_home(tmp_path)
    return with_login(load_profile("codex"), {"CODEX_HOME": str(home)}), home


@pytest.mark.parametrize("refused", [False, True])
def test_the_version_preflight_drops_the_login_and_writes_a_refresh_back(tmp_path, monkeypatch, refused):
    profile, home = _carried(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    cfg = tmp_path / "cfg-version"
    monkeypatch.setattr(type(profile), "version", lambda *a, **k: "1.0")

    def check(profile, env, model, bin_path=None, **kw):
        assert (cfg / "auth.json").is_file()
        (cfg / "auth.json").write_text("rotated", encoding="utf-8")
        if refused:
            raise NotSignedIn("not signed in")

    monkeypatch.setattr("dokimi.repos.sign_in.check_signed_in", check)
    if refused:
        with pytest.raises(NotSignedIn):
            checked_version(profile, profile.env(cfg), "m", config_dir=cfg, cwd=tmp_path)
    else:
        checked_version(profile, profile.env(cfg), "m", config_dir=cfg, cwd=tmp_path)
    assert not (cfg / "auth.json").exists()
    assert (home / "auth.json").read_text(encoding="utf-8") == "rotated"


def test_the_container_preflight_drops_the_login_however_it_ends(tmp_path, monkeypatch):
    ctx, opts, fake = _container_case(tmp_path, monkeypatch, LOGGED_OUT)
    opts.profile, home = _carried(tmp_path)
    for name in opts.profile.bin_companions:
        (tmp_path / name).write_text("", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    config = tmp_path / "_eval" / "sign-in" / "config"
    seen = []
    run = fake.run

    def refreshing(spec, **kw):
        seen.append((config / "auth.json").is_file())
        (config / "auth.json").write_text("rotated", encoding="utf-8")
        return run(spec, **kw)

    fake.run = refreshing
    with pytest.raises(NotSignedIn):
        check_container_signed_in(ctx, opts, object(), tmp_path / "_eval")
    assert seen == [True] and not (config / "auth.json").exists()
    assert (home / "auth.json").read_text(encoding="utf-8") == "rotated"


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_link_planted_in_the_config_dir_is_not_followed_on_write_back(tmp_path):
    profile, home = _carried(tmp_path)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, {"CODEX_HOME": str(home)})
    secret = tmp_path / "id_ed25519"
    secret.write_text("host secret", encoding="utf-8")
    (run_home / "auth.json").unlink()
    (run_home / "auth.json").symlink_to(secret)  # what a container with the config mount could do
    drop_login(profile, run_home)
    assert (home / "auth.json").read_text(encoding="utf-8") == LOGIN
    assert not (run_home / "auth.json").exists() and not (run_home / "auth.json").is_symlink()
    assert secret.read_text(encoding="utf-8") == "host secret"


def test_a_competing_credential_set_by_the_profile_is_refused(tmp_path):
    import dataclasses

    home = _codex_home(tmp_path)
    for harness, key in (("codex", "CODEX_API_KEY"), ("claude-code", "ANTHROPIC_API_KEY")):
        plain = load_profile(harness)
        profile = dataclasses.replace(plain, env_set={**plain.env_set, key: "another-key"})
        with pytest.raises(LoginError, match=f"{key}.*env_set"):
            with_login(profile, {"CODEX_HOME": str(home), "CLAUDE_CODE_OAUTH_TOKEN": "t"})


def test_a_write_back_that_fails_after_the_agent_ran_keeps_the_cell_graded(setup, monkeypatch):  # noqa: F811
    def failing(profile, config_dir):
        raise OSError("read-only login directory")

    monkeypatch.setattr("dokimi.repos.runner.drop_login", failing)
    _run(setup, "--carry-login")
    assert list((setup["out"] / "b1").glob("*/result.json"))  # graded and recorded, not lost with the charge


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_link_is_refused_where_the_platform_has_no_nofollow_open(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)  # as on Windows
    profile, home = _carried(tmp_path)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, {"CODEX_HOME": str(home)})
    other = tmp_path / "other.txt"
    other.write_text("another host file", encoding="utf-8")
    (run_home / "auth.json").unlink()
    (run_home / "auth.json").symlink_to(other)
    drop_login(profile, run_home)
    assert (home / "auth.json").read_text(encoding="utf-8") == LOGIN


@pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="file modes")
def test_a_refreshed_copy_that_cannot_be_read_is_reported_not_swallowed(tmp_path):
    profile, home = _carried(tmp_path)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, {"CODEX_HOME": str(home)})
    (run_home / "auth.json").write_text("rotated", encoding="utf-8")
    (run_home / "auth.json").chmod(0)
    with pytest.raises(PermissionError):
        drop_login(profile, run_home)
    assert not (run_home / "auth.json").exists()  # still removed: the login must not stay in a kept dir


def test_a_failed_login_write_back_keeps_the_preflight_charge(tmp_path, monkeypatch, capsys):
    stdout = "\n".join(json.dumps(e) for e in (
        {"type": "system", "subtype": "init", "model": "m", "cwd": "."},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "ok",
         "total_cost_usd": 0.04}))
    ctx, opts, _ = _container_case(tmp_path, monkeypatch, stdout, rc=0)

    def failing(profile, config_dir):
        raise OSError("read-only login directory")

    monkeypatch.setattr("dokimi.repos.sign_in.drop_login", failing)
    assert check_container_signed_in(ctx, opts, object(), tmp_path / "_eval") == pytest.approx(0.04)
    assert "read-only login directory" in capsys.readouterr().err
