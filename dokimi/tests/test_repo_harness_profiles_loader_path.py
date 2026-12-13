# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The host ``python3`` a harness profile's hooks or its agent's shell start keeps the loader path (#1616, #1596 J).

``repo reach`` and ``repo skill-reach`` run the harness on the host, with only the profile's ``env_allow`` names
(docs/repo-evaluation-contract.md: "The child gets only the `env_allow` names"); a relocatable (setup-python)
``python3`` started there does not start without LD_LIBRARY_PATH (macOS: DYLD_LIBRARY_PATH)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace

import pytest

from dokimi.repos.agent_env import add_harness_env
from dokimi.repos.conformance import CODEX_PROFILE
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.reach import scenario_env, scenarios
from dokimi.repos.runner import SUPPORT_HOST
from dokimi.repos.skill_reach import child_env
from tests.loader_path import LOADER_VARS, add_to_the_loader_path, needs_the_loader_path, posix_stand_in

BASH = scenarios(["my docs/AGENTS.md"], ("bash",))[0]
READ = scenarios(["my docs/AGENTS.md"], ("read",))[0]


@pytest.fixture
def python3_on_path(tmp_path, monkeypatch):
    """Put first on PATH a ``python3`` that starts, running the shell line *then*, only when both loader names
    reach it; give this process the loader path, as setup-python does on a runner."""
    def put(then: str) -> None:
        lib = str(tmp_path / "toolcache" / "lib")
        needs_the_loader_path(tmp_path / "bin" / "python3", lib, then)
        monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "bin"), os.environ["PATH"]]))
        add_to_the_loader_path(monkeypatch, lib)
    return put


@pytest.fixture
def relocatable_python3(python3_on_path):
    """That ``python3`` runs this interpreter."""
    python3_on_path(f'exec "{sys.executable}" "$@"')


def _hook(command: str, env: dict[str, str], call: str) -> subprocess.CompletedProcess[str]:
    """Run a PreToolUse hook ``command`` on a Bash call, as Claude Code does: through ``sh`` with the harness's env."""
    stdin = json.dumps({"tool_name": "Bash", "tool_input": {"command": call}})
    return subprocess.run(["sh", "-c", command], input=stdin, env=env, text=True, capture_output=True, timeout=60)


@posix_stand_in
@pytest.mark.usefixtures("relocatable_python3")
def test_the_reach_bash_hook_admits_the_probe_cat_under_a_relocatable_python3(tmp_path):
    profile = load_profile("claude-code")
    argv = profile.argv(prompt="p", model="m", tools="bash")
    [hook] = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PreToolUse"]
    env = scenario_env(profile, BASH, tmp_path / "cfg").resolve()
    admitted = _hook(hook["hooks"][0]["command"], env, BASH.command)
    assert admitted.returncode == 0, admitted.stderr  # on main: exit 2, every read refused
    assert _hook(hook["hooks"][0]["command"], env, "id").returncode == 2


@posix_stand_in
@pytest.mark.usefixtures("relocatable_python3")
def test_the_no_background_hook_refuses_a_background_command_under_a_relocatable_python3(tmp_path):
    profile = load_profile("claude-code")
    profile.write_config(tmp_path / "cfg", {"config_dir": (tmp_path / "cfg").as_posix(),
                                            "support_dir": SUPPORT_HOST.as_posix()})
    [hook] = json.loads((tmp_path / "cfg" / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    env = scenario_env(profile, BASH, tmp_path / "cfg").resolve()
    refused = _hook(hook["hooks"][0]["command"], env, "make &")
    assert refused.returncode == 2, refused.stderr  # on main: 127, a hook error that lets the command run
    assert _hook(hook["hooks"][0]["command"], env, "make").returncode == 0


@posix_stand_in
@pytest.mark.parametrize("profile_ref", ["codex", str(CODEX_PROFILE)])
def test_the_codex_shell_on_the_host_starts_a_relocatable_python3(tmp_path, python3_on_path, profile_ref):
    """Codex's none, read and skills modes keep a shell, which inherits the harness's env."""
    python3_on_path("echo started")
    profile = load_profile(profile_ref)
    for env in (scenario_env(profile, READ, tmp_path / "cfg"), child_env(profile, tmp_path / "cfg", tmp_path / "home")):
        proc = subprocess.run(["sh", "-c", "python3"], env=env.resolve(), text=True, capture_output=True, timeout=60)
        assert (proc.returncode, proc.stdout) == (0, "started\n"), proc.stderr


@pytest.mark.parametrize("profile_ref", ["claude-code", "codex", str(CODEX_PROFILE)])
def test_the_agent_container_gets_no_host_loader_path(monkeypatch, profile_ref):
    """The host's library dirs mean nothing in the image: ``repo run`` passes neither name (as #1795 kept)."""
    profile = load_profile(profile_ref)
    assert set(LOADER_VARS) <= set(profile.env_allow)
    for name in LOADER_VARS:
        monkeypatch.setenv(name, "/opt/hostedtoolcache/Python/3.14.0/x64/lib")
    monkeypatch.setenv("NO_PROXY", "host-value")  # an ordinary forwarded name, for contrast
    env: dict[str, str] = {}
    passed = add_harness_env(profile, env, "/cfg")
    assert "NO_PROXY" in passed
    assert not set(LOADER_VARS) & (set(passed) | set(env))


def test_a_profiles_own_loader_path_still_reaches_the_agent_container(monkeypatch):
    """Only the host's value is dropped: the contract's env_set still applies (docs/repo-evaluation-contract.md)."""
    profile = load_profile("claude-code")
    profile = replace(profile, env_set={**profile.env_set, "LD_LIBRARY_PATH": "/opt/agent/lib"})
    for name in LOADER_VARS:
        monkeypatch.setenv(name, "/opt/hostedtoolcache/Python/3.14.0/x64/lib")
    env: dict[str, str] = {}
    passed = add_harness_env(profile, env, "/cfg")
    assert env["LD_LIBRARY_PATH"] == "/opt/agent/lib"
    assert "DYLD_LIBRARY_PATH" not in env and not set(LOADER_VARS) & set(passed)
