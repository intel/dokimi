# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claude-code profile passes every Claude credential the rest of Dokimi passes (no LLM)."""

from __future__ import annotations

from dokimi.llm_cli import CLAUDE_ENV_KEEP
from dokimi.repos.harness_profile import load_profile


def test_the_claude_code_profile_forwards_the_oauth_token(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-token")
    env = load_profile("claude-code").env(tmp_path / "cfg")
    assert "CLAUDE_CODE_OAUTH_TOKEN" in env.allow


def test_the_profile_and_the_cli_provider_agree_on_claude_credentials():
    allow = set(load_profile("claude-code").env_allow)
    # CLAUDE_CONFIG_DIR is set per run by the profile itself; the rest are credentials.
    missing = {k for k in CLAUDE_ENV_KEEP if k != "CLAUDE_CONFIG_DIR" and k != "CLAUDE_CODE_GIT_BASH_PATH"} - allow
    assert not missing, f"credentials the claude-cli provider keeps but repo reach drops: {sorted(missing)}"
