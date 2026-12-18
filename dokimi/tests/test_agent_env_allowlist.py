# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which environment variables an agent process gets, on each launch path (#229 P2-2).

``tasks run`` (and ``catalog trigger-probe``, the fidelity client) filters by the allow-list of
:mod:`dokimi.harnesses.agent_sandbox`, built in :mod:`dokimi.repos.agent_env` from the
claude-code profile, after merging the ``env`` block of the operator's ``settings.json``;
``repo run``, ``repo reach`` and ``repo skill-reach`` forward a profile's ``env_allow``. The lists below are written
out name by name, so a change of either list fails here and is a change on purpose.
"""

from __future__ import annotations

import json

import pytest

from dokimi.harnesses.agent_sandbox import AgentWorkspace, agent_env, denied_env_names, operator_source_env
from dokimi.repos import agent_env as allowlist
from dokimi.repos.agent_env import add_harness_env
from dokimi.repos.harness_profile import builtin_profiles, load_profile

_PROXIES = ("http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")

TASKS_RUN = frozenset({
    "PATH", "LANG", "LANGUAGE", "TERM", "TZ", "SHELL", "USER", "LOGNAME", *_PROXIES,
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "NODE_OPTIONS",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID", "ANTHROPIC_VERTEX_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD", "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_GATEWAY", "ANTHROPIC_AWS_WORKSPACE_ID", "ANTHROPIC_GOOGLE_CLOUD_PROJECT",
    "ANTHROPIC_GOOGLE_CLOUD_LOCATION", "ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID",
    "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY", "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH", "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS", "AWS_CA_BUNDLE", "CLAUDE_CODE_MAX_RETRIES", "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "CLOUD_ML_REGION", "GOOGLE_APPLICATION_CREDENTIALS",
    "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE", "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
    "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE",
})
# Names passed by prefix, one sample each, and near misses that are not.
TASKS_RUN_BY_PREFIX = ("LC_ALL", "LC_CTYPE", "VERTEX_REGION_CLAUDE_3_5_SONNET", "AWS_CONTAINER_CREDENTIALS_FULL_URI")
NEAR_MISSES = ("XLC_ALL", "lc_all", "AWS_CONTAINER_CREDENTIALS", "VERTEX_REGION", "PATH_X", "path", "AWS_REGIONS")
# What the operator often has set and no agent gets.
OPERATOR_ONLY = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT", "GITHUB_TOKEN", "GH_TOKEN",
                 "OPENAI_API_KEY", "HF_TOKEN", "PWD", "SHLVL", "CODEX_API_KEY", "COPILOT_GITHUB_TOKEN")
SEAL = {"CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1", "CLAUDE_CODE_DISABLE_CLAUDE_API_SKILL": "1",
        "CLAUDE_CODE_DISABLE_POLICY_SKILLS": "1"}

# repo run / reach / skill-reach: each built-in profile's env_allow, in its order (the batch ledger keys on it).
_BASE = ("PATH", "HOME", "LANG", "SYSTEMROOT")
_CODEX = ("CODEX_API_KEY", "OPENAI_BASE_URL", *_PROXIES)
_COPILOT = ("COPILOT_GITHUB_TOKEN", "COPILOT_PROVIDER_BASE_URL", "COPILOT_PROVIDER_TYPE", "COPILOT_PROVIDER_API_KEY",
            "COPILOT_PROVIDER_BEARER_TOKEN", "COPILOT_PROVIDER_WIRE_API", "COPILOT_PROVIDER_MODEL_ID",
            "COPILOT_PROVIDER_WIRE_MODEL", "COPILOT_OFFLINE", *_PROXIES)
REPO_RUN = {
    "claude-code": (*_BASE, "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "AWS_REGION", "AWS_BEARER_TOKEN_BEDROCK",
                    "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                    *_PROXIES),
    "codex": (*_BASE, "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", *_CODEX),
    "codex-review": (*_BASE, *_CODEX),
    "copilot": (*_BASE, *_COPILOT),
    "copilot-review": (*_BASE, *_COPILOT),
}
# Inside repo run's container the host's PATH, HOME, SYSTEMROOT and library dirs are not passed.
_NOT_INTO_CONTAINER = {"PATH", "HOME", "SYSTEMROOT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"}


def _every_name() -> dict[str, str]:
    names = {*TASKS_RUN, *TASKS_RUN_BY_PREFIX, *NEAR_MISSES, *OPERATOR_ONLY, *(n for v in REPO_RUN.values() for n in v)}
    return {n: f"value-of-{n}" for n in sorted(names)}


def _settings(config, env_block) -> None:
    config.mkdir(parents=True, exist_ok=True)
    (config / "settings.json").write_text(json.dumps({"env": env_block, "model": "opus"}), encoding="utf-8")


def test_tasks_run_passes_exactly_the_pinned_names_and_prefixes():
    assert allowlist.sandbox_names() == TASKS_RUN
    assert allowlist.SANDBOX_PREFIXES == ("LC_", "AWS_CONTAINER_CREDENTIALS_", "VERTEX_REGION_")
    source = _every_name()
    expected = {n: source[n] for n in (*TASKS_RUN, *TASKS_RUN_BY_PREFIX)}
    assert agent_env(source) == {**expected, **SEAL}
    assert set(denied_env_names(source)) == set(source) - set(expected) - {"HOME", "PWD", "SHLVL"}


def test_tasks_run_merges_the_settings_env_over_the_environment_then_filters(tmp_path):
    config = tmp_path / "claude"
    _settings(config, {"CLAUDE_CODE_USE_VERTEX": "1", "ANTHROPIC_VERTEX_PROJECT_ID": "proj", "AWS_REGION": "eu-west-1",
                       "GITHUB_TOKEN": "from-settings", "LC_ALL": "C.UTF-8", "MAX_THINKING_TOKENS": 9})
    environ = {"CLAUDE_CONFIG_DIR": str(config), "PATH": "/bin", "AWS_REGION": "us-east-2", "HF_TOKEN": "hf"}
    workspace = AgentWorkspace(root=tmp_path / "ws")
    env = workspace.env(operator_source_env(environ), {"EXTRA": "kept"})
    assert env == {"PATH": "/bin", "AWS_REGION": "eu-west-1", "CLAUDE_CODE_USE_VERTEX": "1",
                   "ANTHROPIC_VERTEX_PROJECT_ID": "proj", "LC_ALL": "C.UTF-8", "EXTRA": "kept", **SEAL,
                   "HOME": str(tmp_path / "ws" / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "ws" / "config"),
                   "TMPDIR": str(tmp_path / "ws" / "home")}


def test_tasks_run_without_a_settings_file_passes_the_environment_filtered(tmp_path):
    source = {**_every_name(), "CLAUDE_CONFIG_DIR": str(tmp_path / "none")}
    assert operator_source_env(source) == source
    assert set(agent_env(operator_source_env(source))) == TASKS_RUN | set(TASKS_RUN_BY_PREFIX) | set(SEAL)


def test_every_built_in_profile_is_pinned():
    assert sorted(REPO_RUN) == builtin_profiles()


@pytest.mark.parametrize("name", sorted(REPO_RUN))
def test_repo_run_forwards_exactly_the_profile_names_in_order(name, tmp_path):
    profile = load_profile(name)
    assert profile.env_allow == REPO_RUN[name]
    assert profile.forwarded == REPO_RUN[name]
    env = profile.env(tmp_path / "cfg").resolve(_every_name())
    assert set(env) == set(REPO_RUN[name]) | set(profile.env_set) | ({profile.config_dir_env} - {None})


@pytest.mark.parametrize("name", sorted(REPO_RUN))
def test_repo_run_container_gets_the_profile_names_by_name_and_no_settings_env(name, tmp_path, monkeypatch):
    profile = load_profile(name)
    config = tmp_path / "home" / ".claude"
    _settings(config, {"CLAUDE_CODE_USE_VERTEX": "1", "ANTHROPIC_FOUNDRY_API_KEY": "foundry"})
    for key, value in {**_every_name(), "HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(config)}.items():
        monkeypatch.setenv(key, value)
    env: dict[str, str] = {}
    passed = add_harness_env(profile, env, str(tmp_path / "cfg"))
    assert passed == tuple(n for n in REPO_RUN[name] if n not in _NOT_INTO_CONTAINER)
    assert set(env) == set(profile.env_set) | ({profile.config_dir_env} - {None})


def test_repo_run_claude_code_lacks_what_tasks_run_passes():
    """The gap #229 P2-2 closes in a later change: today repo run forwards 16 of tasks run's 71 names."""
    claude = set(REPO_RUN["claude-code"])
    assert claude - TASKS_RUN == {"HOME", "SYSTEMROOT"}
    assert len(TASKS_RUN - claude) == 55
    assert {"CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_ACCESS_KEY_ID"} <= TASKS_RUN - claude


def test_a_name_the_profile_forwards_is_not_listed_again_for_the_sandbox():
    """Moving a name into the claude-code profile's env_allow must take it out of the sandbox's own list."""
    profile = set(load_profile("claude-code").env_allow)
    assert not allowlist._SANDBOX_ONLY & profile
    assert allowlist._SANDBOX_SKIPS <= profile
