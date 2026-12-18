# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fixtures shared by the install evaluation tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.scorecard import install, install_agents


PK = ["scikit-learn-intelex", "sklearnex"]
M = {"product": "x", "install": {"recommended": "pypi", "acceptable": ["conda-forge"], "channels": {
    "intel-conda": {"kind": "conda", "channel": "https://software.repos.intel.com/python/conda/"},
    "intel-pypi": {"kind": "pip", "extra_index_urls": ["https://software.repos.intel.com/python/pypi"]}}},
    "agent_choice": {"prompt": "Make my sklearn code faster", "packages": PK, "repeats": 2, "os": ["linux"]}}
GOLDEN = {"install": ["scikit-learn-intelex"], "run": "print('accelerated')", "success": "accelerated"}


def profile(channel: str | None = None, *, badge: bool = True, os_name: str = "linux") -> dict:
    p = {"id": f"{os_name}-{channel or 'pypi'}", "os": os_name, "python": "3.12", "golden_path": GOLDEN, "badge": badge}
    return {**p, "channel": channel} if channel else p


def write_venv(venv: Path) -> Path:
    py = install_agents.venv_bin(venv) / ("python.exe" if install.os.name == "nt" else "python")
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    (venv / "pyvenv.cfg").write_text("", encoding="utf-8")
    return py


def command_trace(command: str) -> str:
    use = {"type": "tool_use", "id": "install", "name": "Bash", "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": "install", "content": "done"}
    return "\n".join(json.dumps({"type": kind, "message": {"content": [block]}})
                     for kind, block in [("assistant", use), ("user", result)])


class StubInstallAgent:
    trace_format = "claude-stream-json"

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.env = env or {}

    def launch(self, prompt, model, config, route):
        return ["agent"], self.env


def run_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict], *extra: str) -> tuple[int, list]:
    """Run ``eval install`` on a two-profile manifest with run_profile answering ``rows``; (exit code, calls)."""
    from dokimi.cli import main

    path = tmp_path / "m.yaml"
    path.write_text(json.dumps({**M, "profiles": [profile(), profile("conda-forge")]}), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    monkeypatch.setattr(install, "run_profile", lambda m, p, **_: calls.append(p) or rows[len(calls) - 1])
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(path), *extra])
    try:
        main()
    except SystemExit as exc:
        return int(exc.code or 0), calls
    return 0, calls
