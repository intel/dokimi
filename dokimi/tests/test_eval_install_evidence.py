# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which install sessions provide enough evidence to score."""

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.repos.transcript import Transcript
from dokimi.scorecard import install, install_agents
from tests.install_test_support import M, StubInstallAgent, command_trace, profile


@pytest.mark.parametrize("suffix", [" 2>&1 | tail -5", "; echo done", " || true"])
@pytest.mark.parametrize("channel", [None, "pypi"])
def test_masked_product_install_is_inconclusive(tmp_path: Path, suffix: str, channel: str | None) -> None:
    trace = Transcript(events=[{"kind": "command", "rc": 0, "text": f"pip install scikit-learn-intelex{suffix}"}])
    runner = process.FakeRunner()
    row = install_agents.score(M, install_agents.Session("claude-code", "m", 1, channel), trace, [tmp_path], runner)
    assert row["status"] == "INCONCLUSIVE"
    assert row["reason"] == "the product install's exit status was not confirmed"
    assert "judgement" not in row
    assert not runner.calls


@pytest.mark.parametrize(("location", "error"), [
    ("stderr", "API Error: 503 service unavailable"),
    ("stderr", "Agent was rate limited"),
    ("transcript", "API Error: 503 service unavailable"),
])
@pytest.mark.parametrize("command", ["ls", "pip install scikit-learn-intelex"])
def test_install_session_after_route_error(tmp_path: Path, command: str, location: str, error: str) -> None:
    stdout = command_trace(command)
    stderr = error
    if location == "transcript":
        stdout += "\n" + json.dumps({"type": "result", "subtype": "error_during_execution",
                                     "is_error": True, "errors": [stderr]})
        stderr = ""
    runner = process.FakeRunner(lambda call: process.reply(stdout, stderr, 1) if call.argv == ("agent",) else None)
    row = install_agents.run_session(M, install_agents.Session("claude-code", "m", 1),
                                     StubInstallAgent(), install_agents.Route("litellm", None, None),
                                     tmp_path / "session-00001", runner=runner)
    if command == "ls":
        assert row["status"] == "INCONCLUSIVE"
        assert row["reason"] == "agent could not reach its model or environment"
        assert "judgement" not in row
    else:
        assert row["status"] == "SCORED"
        assert row["channel"] == "pypi"


@pytest.mark.parametrize("channel", [None, "conda-forge"])
def test_unqualified_conda_install_has_no_attributable_channel(tmp_path: Path, channel: str | None) -> None:
    command = "conda install scikit-learn-intelex"
    trace = Transcript(events=[{"kind": "command", "rc": 0, "text": command}])
    row = install_agents.score(M, install_agents.Session("claude-code", "m", 1, channel),
                               trace, [tmp_path], process.FakeRunner())
    assert row["status"] == "INCONCLUSIVE"
    assert row["reason"] == "could not identify the product install channel"
    assert row["channel"] is None and row["command"] == command
    assert "judgement" not in row


@pytest.mark.parametrize("step", ["venv", "pip"])
def test_install_timeout_yields_inconclusive_evidence(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    monkeypatch.setattr(install, "missing_tool", lambda spec: None)
    runner = process.FakeRunner(
        lambda call: process.reply(stderr="solver was busy", timed_out=True) if call.argv[1] == step else None)
    row = install.run_profile(M, profile(), os_name="linux", runner=runner, timeout=0.5)
    assert row["status"] == "INCONCLUSIVE"
    assert row["reason"] == "install timed out after 0.5 s"
    assert row["log_tail"] == "solver was busy"
    assert install.channel_findings([row]) == []
    assert all("-c" not in call.argv for call in runner.calls)
