# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--carry-login`` hardening: the execution id, how the login file is written, and where a kept dir leaves it (no LLM)."""

from __future__ import annotations

import dataclasses
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.batch_ledger import execution_id
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.login_carry import OVERRIDES, LoginError, copy_login, drop_login, with_login
from dokimi.repos.reach import Scenario, run_reach, scenario_env
from dokimi.repos.skill_reach import load_catalogue, run_skill_reach
from tests.test_repo_reach import _profile, _repo

LOGIN = '{"tokens": {"access_token": "fake"}}'


def _codex_home(root: Path) -> Path:
    home = root / "operator-codex"
    home.mkdir()
    (home / "auth.json").write_text(LOGIN, encoding="utf-8")
    return home


def test_a_carried_login_is_another_execution(tmp_path):
    home = _codex_home(tmp_path)
    plain = load_profile("codex")
    carried = with_login(plain, {"CODEX_HOME": str(home)})
    assert execution_id(carried, "none") != execution_id(plain, "none")
    assert execution_id(plain, "none") == execution_id(dataclasses.replace(plain, carry_login=False), "none")
    claude = with_login(load_profile("claude-code"), {"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    assert execution_id(claude, "none") != execution_id(load_profile("claude-code"), "none")


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_the_login_is_never_written_readable_and_a_failed_copy_leaves_none(tmp_path, monkeypatch):
    home = _codex_home(tmp_path)
    profile = with_login(load_profile("codex"), {"CODEX_HOME": str(home)})
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    old = os.umask(0o022)
    try:
        monkeypatch.setattr(Path, "chmod", lambda *a, **k: (_ for _ in ()).throw(OSError("no chmod here")))
        copy_login(profile, run_home, {"CODEX_HOME": str(home)})  # no chmod is needed: the file is born 0600
        assert stat.S_IMODE((run_home / "auth.json").stat().st_mode) == 0o600
        (run_home / "auth.json").unlink()
        monkeypatch.setattr("os.replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            copy_login(profile, run_home, {"CODEX_HOME": str(home)})
    finally:
        os.umask(old)
    assert list(run_home.iterdir()) == []  # neither the login nor a half-written copy


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_the_login_replaces_a_symlink_at_its_path_without_following_it(tmp_path):
    home = _codex_home(tmp_path)
    profile = with_login(load_profile("codex"), {"CODEX_HOME": str(home)})
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (run_home / "auth.json").symlink_to(victim)
    copy_login(profile, run_home, {"CODEX_HOME": str(home)})
    assert victim.read_text(encoding="utf-8") == "keep"
    assert not (run_home / "auth.json").is_symlink()


def _codexish(tmp_path: Path) -> Path:
    raw = yaml.safe_load(_profile(tmp_path).read_text(encoding="utf-8"))
    raw["config_dir_env"] = "CODEX_HOME"
    path = tmp_path / "codexish.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


@pytest.mark.parametrize("mode", ["ok", "crash"])
def test_a_kept_reach_fixture_holds_no_login(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path)))
    monkeypatch.setenv("FAKE_MODE", mode)
    tree = WorkTree(_repo(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
              profile=with_login(load_profile(_codexish(tmp_path))), model="m", out_dir=tmp_path / "out",
              work_dir=work, salt="s", kinds=("root",), keep=True)
    assert list(work.rglob("*")) and not list(work.rglob("auth.json"))


def test_a_kept_skill_reach_fixture_holds_no_login(tmp_path, monkeypatch):
    from tests.test_skill_reach import ONLY, _edit_profile

    monkeypatch.setattr("dokimi.repos.skill_reach.check_ancestors", lambda *a, **k: None, raising=False)
    monkeypatch.setattr("dokimi.repos.skill_reach.check_skill_ancestors", lambda *a, **k: None)
    monkeypatch.setenv("CODEX_HOME", str(_codex_home(tmp_path)))
    monkeypatch.setenv("FAKE_MODE", "ok")
    profile = with_login(load_profile(str(_edit_profile(tmp_path, "codexish.yaml", config_dir_env="CODEX_HOME"))))
    work = tmp_path / "work"
    work.mkdir()
    run_skill_reach(profile=profile, model="m", out_dir=tmp_path / "out", cases=[c for c in load_catalogue()
                    if c.id in ONLY], work_dir=work, salt="s", timeout_s=60, keep=True)
    assert list(work.rglob("*")) and not list(work.rglob("auth.json"))


def test_a_carried_reach_run_gets_a_fixture_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/operator/home")
    scenario = Scenario(id="cwd=.", cwd="", tools="read", read="x")
    home = tmp_path / "home"
    plain = dataclasses.replace(load_profile(_codexish(tmp_path)), env_allow=("HOME",))
    assert scenario_env(plain, scenario, tmp_path / "cfg", home).resolve(os.environ)["HOME"] == "/operator/home"
    env = scenario_env(dataclasses.replace(plain, carry_login=True), scenario, tmp_path / "cfg", home).resolve(os.environ)
    assert env["HOME"] == str(home) and env["USERPROFILE"] == str(home) and home.is_dir()
    assert env["XDG_CONFIG_HOME"] == str(home / ".config")


def test_skill_reach_cli_carries_the_login_only_when_asked(tmp_path, monkeypatch, capsys):
    from dokimi.cli import build_parser
    from tests.cli_refusal import refusal
    from tests.test_skill_reach import _edit_profile

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty"))
    profile = _edit_profile(tmp_path, "codexish.yaml", config_dir_env="CODEX_HOME")
    base = ["repo", "skill-reach", "--model", "m", "--harness", str(profile), "--dry-run"]
    build_parser().parse_args(base).func(build_parser().parse_args(base))  # not asked: no login needed
    capsys.readouterr()
    args = build_parser().parse_args([*base, "--carry-login"])
    with refusal() as out:
        args.func(args)
    assert out.code == 2 and "no fake login" in capsys.readouterr().err


def test_a_refreshed_login_is_written_back_before_the_copy_is_dropped(tmp_path):
    home = _codex_home(tmp_path)
    environ = {"CODEX_HOME": str(home)}
    profile = with_login(load_profile("codex"), environ)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, environ)
    (run_home / "auth.json").write_text('{"tokens": {"refresh_token": "rotated"}}', encoding="utf-8")
    drop_login(profile, run_home)
    assert not (run_home / "auth.json").exists()
    assert "rotated" in (home / "auth.json").read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE((home / "auth.json").stat().st_mode) == 0o600


def test_an_unchanged_copy_or_a_source_that_moved_on_is_not_written_back(tmp_path):
    home = _codex_home(tmp_path)
    environ = {"CODEX_HOME": str(home)}
    profile = with_login(load_profile("codex"), environ)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, environ)
    drop_login(profile, run_home)
    assert (home / "auth.json").read_text(encoding="utf-8") == LOGIN
    copy_login(profile, run_home, environ)
    (run_home / "auth.json").write_text("stale refresh", encoding="utf-8")
    (home / "auth.json").write_text("newer login", encoding="utf-8")  # another run already wrote its refresh back
    drop_login(profile, run_home)
    assert (home / "auth.json").read_text(encoding="utf-8") == "newer login"
    assert not (run_home / "auth.json").exists()


_HOLDER = """
import sys
from pathlib import Path
from dokimi.repos.login_carry import _source_lock
source = Path(sys.argv[1])
with _source_lock(source):
    print("locked", flush=True)
    sys.stdin.readline()
    source.write_text("newer login", encoding="utf-8")
"""


@pytest.mark.skipif(os.name != "posix", reason="flock")
def test_a_write_back_waits_for_another_process_refreshing_the_same_login(tmp_path):
    home = _codex_home(tmp_path)
    environ = {"CODEX_HOME": str(home)}
    profile = with_login(load_profile("codex"), environ)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, environ)
    (run_home / "auth.json").write_text("stale refresh", encoding="utf-8")
    done = threading.Event()
    other = subprocess.Popen([sys.executable, "-c", _HOLDER, str(home / "auth.json")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parents[1])
    try:
        assert other.stdout.readline().strip() == "locked"  # a second dokimi process holds the login lock
        worker = threading.Thread(target=lambda: (drop_login(profile, run_home), done.set()))
        worker.start()
        assert not done.wait(0.3)  # the compare and write wait for that process; they do not race its refresh
        other.stdin.write("go\n")
        other.stdin.flush()
        worker.join(10)
        other.wait(10)
    finally:
        other.kill()
        other.wait()
        other.stdin.close()
        other.stdout.close()
    assert done.is_set()
    assert (home / "auth.json").read_text(encoding="utf-8") == "newer login"


@pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="file modes")
def test_an_unreadable_login_is_refused_before_any_run(tmp_path):
    home = _codex_home(tmp_path)
    (home / "auth.json").chmod(0)
    with pytest.raises(LoginError, match="cannot read the codex login"):
        with_login(load_profile("codex"), {"CODEX_HOME": str(home)})


@pytest.mark.parametrize("harness, environ", [
    ("codex", {"CODEX_API_KEY": "k"}),
    ("claude-code", {"CLAUDE_CODE_OAUTH_TOKEN": "t", "ANTHROPIC_API_KEY": "k"}),
])
def test_a_credential_that_wins_over_the_login_is_refused(tmp_path, harness, environ):
    home = _codex_home(tmp_path)
    with pytest.raises(LoginError, match="wins over"):
        with_login(load_profile(harness), {"CODEX_HOME": str(home), **environ})


@pytest.mark.parametrize("name", OVERRIDES["CLAUDE_CONFIG_DIR"] + OVERRIDES["CODEX_HOME"])
def test_every_listed_override_is_refused(tmp_path, name):
    home = _codex_home(tmp_path)
    harness = "codex" if name in OVERRIDES["CODEX_HOME"] else "claude-code"
    profile = dataclasses.replace(load_profile(harness), env_set={name: "1"})
    with pytest.raises(LoginError, match=name):
        with_login(profile, {"CODEX_HOME": str(home), "CLAUDE_CODE_OAUTH_TOKEN": "t"})


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_refreshed_login_is_written_to_the_file_a_link_points_at(tmp_path):
    real = tmp_path / "dotfiles"
    real.mkdir()
    (real / "auth.json").write_text("old", encoding="utf-8")
    home = tmp_path / "operator-codex"
    home.mkdir()
    (home / "auth.json").symlink_to(real / "auth.json")
    environ = {"CODEX_HOME": str(home)}
    profile = with_login(load_profile("codex"), environ)
    run_home = tmp_path / "run-home"
    run_home.mkdir()
    copy_login(profile, run_home, environ)
    (run_home / "auth.json").write_text("refreshed", encoding="utf-8")
    drop_login(profile, run_home)
    assert (home / "auth.json").is_symlink()
    assert (real / "auth.json").read_text(encoding="utf-8") == "refreshed"


def test_the_login_variable_is_forwarded_once():
    profile = with_login(load_profile("claude-code"), {"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    assert profile.forwarded.count("CLAUDE_CODE_OAUTH_TOKEN") == 1
