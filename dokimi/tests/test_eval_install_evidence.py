# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which install sessions provide enough evidence to score."""

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.repos.transcript import Transcript
from dokimi.scorecard import install_agents
from tests.install_test_support import M, StubInstallAgent, command_trace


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


@pytest.mark.parametrize("location", ["stderr", "transcript"])
@pytest.mark.parametrize("command", ["ls", "pip install scikit-learn-intelex"])
def test_install_session_after_route_error(tmp_path: Path, command: str, location: str) -> None:
    stdout = command_trace(command)
    stderr = "API Error: 503 service unavailable"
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
