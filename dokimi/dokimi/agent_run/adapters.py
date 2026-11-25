# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Headless coding CLI launchers and model-route configuration."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from dokimi.utils import InputError


class Unavailable(RuntimeError):
    """The requested environment cannot run a session."""


@dataclass(frozen=True)
class Route:
    name: str
    endpoint: str | None
    key_env: str

    def __post_init__(self) -> None:
        if self.endpoint:
            parts = urlsplit(self.endpoint)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.query or parts.fragment:
                raise InputError("--endpoint needs a plain HTTP(S) base URL without credentials, query or fragment")

    def credential(self) -> str:
        value = os.environ.get(self.key_env)
        if not value:
            raise Unavailable(f"missing route credential in {self.key_env}")
        return value


class Adapter(Protocol):
    trace_format: str

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]: ...


@dataclass
class ClaudeCode:
    trace_format: str = "claude-stream-json"

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]:
        cmd = ["claude", "-p", prompt, "--model", model, "--max-turns", "40", "--output-format", "stream-json",
               "--verbose", "--permission-mode", "bypassPermissions"]
        env = {"CLAUDE_CONFIG_DIR": str(config)}
        if route.name == "bedrock":
            env["CLAUDE_CODE_USE_BEDROCK"] = "1"
            env.update({k: os.environ[k] for k in (
                "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
            ) if k in os.environ})
            if route.endpoint:
                env["ANTHROPIC_BEDROCK_BASE_URL"] = route.endpoint
            if route.key_env in os.environ:
                env["AWS_BEARER_TOKEN_BEDROCK"] = route.credential()
        else:
            env["ANTHROPIC_BASE_URL"] = route.endpoint or "http://localhost:4000"
            env["ANTHROPIC_AUTH_TOKEN"] = route.credential()
        return cmd, env


@dataclass
class Codex:
    trace_format: str = "codex-json"

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]:
        if route.name == "bedrock" and not route.endpoint:
            raise Unavailable("Codex on Bedrock requires a Responses-compatible --endpoint")
        base = route.endpoint or "http://localhost:4000"
        (config / "config.toml").write_text(
            'model_provider = "dokimi"\napproval_policy = "never"\n'
            '[model_providers.dokimi]\nname = "Dokimi"\nwire_api = "responses"\n'
            f'base_url = {json.dumps(base)}\nenv_key = "DOKIMI_AGENT_ROUTE_KEY"\n', encoding="utf-8",
        )
        cmd = ["codex", "exec", "--json", "--skip-git-repo-check", "--model", model,
               "--sandbox", "workspace-write", "-c", "sandbox_workspace_write.network_access=true", "--", prompt]
        env = {"CODEX_HOME": str(config), "DOKIMI_AGENT_ROUTE_KEY": route.credential()}
        return cmd, env


_BUILTINS: dict[str, type[ClaudeCode] | type[Codex]] = {"claude-code": ClaudeCode, "codex": Codex}


def adapter_for(name: str) -> Adapter:
    if name in _BUILTINS:
        return _BUILTINS[name]()
    found = list(entry_points(group="dokimi.agent_adapters", name=name))
    if len(found) != 1:
        raise InputError(f"expected one adapter named {name!r}; built-ins are claude-code and codex")
    adapter: Adapter = found[0].load()()
    return adapter
