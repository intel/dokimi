# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Headless coding CLI launchers and model-route configuration."""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from dokimi.repos.events import TRACE_FORMATS
from dokimi.files import InputError

_WINDOWS = os.name == "nt"
_NPM_ENTRYPOINTS = {
    "claude": ("@anthropic-ai/claude-code/bin/claude.exe", "@anthropic-ai/claude-code/cli.js"),
    "codex": ("@openai/codex/bin/codex.js",),
}


class Unavailable(RuntimeError):
    """The requested environment cannot run a session."""


class MissingCredential(Unavailable):
    """The selected route requires a credential the environment does not supply."""


@dataclass(frozen=True)
class Route:
    name: str
    endpoint: str | None
    key_env: str | None

    def __post_init__(self) -> None:
        if self.key_env is not None and not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", self.key_env):
            raise InputError("--key-env needs an environment variable name")
        if self.endpoint:
            self._validate_endpoint()

    def _validate_endpoint(self) -> None:
        try:
            parts = urlsplit(self.endpoint or "")
            _ = parts.port
        except ValueError:
            raise InputError("--endpoint is not a valid HTTP(S) URL") from None
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or any(c.isspace() for c in self.endpoint or "")):
            raise InputError("--endpoint needs a plain HTTP(S) base URL without credentials, query or fragment")

    def credential(self) -> str:
        name = self.key_env or "LITELLM_KEY"
        value = os.environ.get(name)
        if not value:
            raise MissingCredential(f"missing route credential in {name}")
        return value


class Adapter(Protocol):
    trace_format: str

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]: ...


def _command(name: str) -> list[str]:
    if not _WINDOWS:
        return [name]
    executable = shutil.which(f"{name}.exe")
    if executable:
        return [str(Path(executable).absolute())]
    shim = shutil.which(f"{name}.cmd")
    if not shim:
        raise Unavailable(f"{name} was not found on PATH")
    prefix = Path(shim).absolute().parent
    # Resolve the known npm entry point directly so a multiline prompt never passes through cmd.exe.
    for relative in _NPM_ENTRYPOINTS[name]:
        entry = prefix / "node_modules" / relative
        if not entry.is_file():
            continue
        if entry.suffix == ".exe":
            return [str(entry)]
        local_node = prefix / "node.exe"
        node = str(local_node) if local_node.is_file() else shutil.which("node.exe")
        if not node:
            raise Unavailable(f"node.exe was not found for the {name} npm installation")
        return [str(Path(node).absolute()), str(entry)]
    raise Unavailable(f"cannot find the {name} npm entry point next to its PATH shim")


@dataclass
class ClaudeCode:
    trace_format: str = "claude-stream-json"

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]:
        cmd = [*_command("claude"), "-p", "--model", model, "--max-turns", "40", "--output-format", "stream-json",
               "--verbose", "--permission-mode", "bypassPermissions", "--no-session-persistence", "--", prompt]
        return cmd, {"CLAUDE_CONFIG_DIR": str(config), **self.route_env(route)}

    def route_env(self, route: Route) -> dict[str, str]:
        env: dict[str, str] = {}
        if route.name == "bedrock":
            env["CLAUDE_CODE_USE_BEDROCK"] = "1"
            env.update({k: os.environ[k] for k in (
                "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
            ) if k in os.environ})
            if route.endpoint:
                env["ANTHROPIC_BEDROCK_BASE_URL"] = route.endpoint
            if route.key_env:
                env["AWS_BEARER_TOKEN_BEDROCK"] = route.credential()
        else:
            env["ANTHROPIC_BASE_URL"] = route.endpoint or "http://localhost:4000"
            env["ANTHROPIC_AUTH_TOKEN"] = route.credential()
        return env


@dataclass
class Codex:
    trace_format: str = "codex-json"

    def launch(self, prompt: str, model: str, config: Path, route: Route) -> tuple[list[str], dict[str, str]]:
        route_env = self.route_env(route)
        base = route.endpoint or "http://localhost:4000"
        (config / "config.toml").write_text(
            'model_provider = "dokimi"\napproval_policy = "never"\n'
            '[model_providers.dokimi]\nname = "Dokimi"\nwire_api = "responses"\n'
            f'base_url = {json.dumps(base)}\nenv_key = "DOKIMI_AGENT_ROUTE_KEY"\n', encoding="utf-8",
            errors="replace",
        )
        cmd = [*_command("codex"), "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--model", model,
               "--sandbox", "workspace-write", "-c", "sandbox_workspace_write.network_access=true", "--", prompt]
        return cmd, {"CODEX_HOME": str(config), **route_env}

    def route_env(self, route: Route) -> dict[str, str]:
        if route.name == "bedrock" and not route.endpoint:
            raise Unavailable("Codex on Bedrock requires a Responses-compatible --endpoint")
        return {"DOKIMI_AGENT_ROUTE_KEY": route.credential()}


_BUILTINS: dict[str, type[ClaudeCode] | type[Codex]] = {"claude-code": ClaudeCode, "codex": Codex}


def adapter_for(name: str) -> Adapter:
    if name in _BUILTINS:
        return _BUILTINS[name]()
    found = list(entry_points(group="dokimi.agent_adapters", name=name))
    if len(found) != 1:
        raise InputError(f"expected one adapter named {name!r}; built-ins are claude-code and codex")
    adapter: Adapter = found[0].load()()
    if adapter.trace_format not in TRACE_FORMATS:
        raise InputError(f"unsupported trace format for agent adapter {name!r}")
    return adapter
