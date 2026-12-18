# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which environment variables an agent gets: ``repo run``'s container cells and the sign-in check, and the
allow-list of :mod:`dokimi.harnesses.agent_sandbox`, which starts from the claude-code profile's."""

from __future__ import annotations

import functools
import os
from pathlib import Path

from .harness_profile import PROFILE_DIR, HarnessProfile, load_profile

# Host values that mean nothing inside the image: the image's PATH and the per-run HOME win.
HOST_ONLY_ENV = frozenset({"PATH", "HOME", "SYSTEMROOT"})
# The host's library dirs, dropped too; a profile's own env_set value of one is kept.
HOST_LOADER_ENV = frozenset({"LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"})


def add_harness_env(profile: HarnessProfile, env: dict[str, str], config_dir: str) -> tuple[str, ...]:
    """Put the profile's environment in ``env``; return the names passed from the host by name only.

    Allow-listed host values (credentials among them) go by name only, never into ``env``; the rest are the
    framework's."""
    harness_env = profile.env(Path(config_dir)).resolve()
    dropped = HOST_ONLY_ENV | (HOST_LOADER_ENV - profile.env_set.keys())
    passed = tuple(k for k in profile.forwarded
                   if k in harness_env and k not in dropped and harness_env[k] == os.environ.get(k))
    env.update({k: v for k, v in harness_env.items() if k not in dropped and k not in passed})
    return passed


# The sandbox passes the claude-code profile's env_allow without these two, plus the names below, which repo run does
# not forward yet (#229 P2-2). HOME: the sandbox sets its own. SYSTEMROOT: never passed by the sandbox, a gap (#229).
_SANDBOX_SKIPS = frozenset({"HOME", "SYSTEMROOT"})
_SANDBOX_ONLY = frozenset({
    "LANGUAGE", "TERM", "TZ", "SHELL", "USER", "LOGNAME",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "NODE_OPTIONS",
    # LLM provider selection and credentials.
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID", "ANTHROPIC_VERTEX_BASE_URL",
    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD", "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_GATEWAY", "ANTHROPIC_AWS_WORKSPACE_ID", "ANTHROPIC_GOOGLE_CLOUD_PROJECT",
    "ANTHROPIC_GOOGLE_CLOUD_LOCATION", "ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID",
    "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY", "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH",
    "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS", "AWS_CA_BUNDLE",
    "CLAUDE_CODE_MAX_RETRIES", "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "CLOUD_ML_REGION", "GOOGLE_APPLICATION_CREDENTIALS",
    "AWS_DEFAULT_REGION", "AWS_PROFILE",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
    "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE",
})
SANDBOX_PREFIXES = ("LC_", "AWS_CONTAINER_CREDENTIALS_", "VERTEX_REGION_")


@functools.cache
def sandbox_names() -> frozenset[str]:
    """The names :func:`dokimi.harnesses.agent_sandbox.agent_env` passes to the agent, besides :data:`SANDBOX_PREFIXES`.

    That is the env of ``tasks run`` (host and docker routes), ``catalog trigger-probe`` and the fidelity client: a name
    moved into the claude-code profile's env_allow, or out of it, changes all of them and ``repo run`` too.

    Read from the built-in file, not by name: ``load_profile("claude-code")`` would take a file of that name in the
    working directory first."""
    profile = load_profile(PROFILE_DIR / "claude-code.yaml")
    return frozenset(profile.env_allow) - _SANDBOX_SKIPS | _SANDBOX_ONLY


def sandbox_allows(name: str) -> bool:
    """Whether the sandbox (:func:`sandbox_names`) passes ``name`` to the agent."""
    return name in sandbox_names() or name.startswith(SANDBOX_PREFIXES)
