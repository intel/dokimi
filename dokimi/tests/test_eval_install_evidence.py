# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which install sessions provide enough evidence to score."""

from pathlib import Path

import pytest

from dokimi import process
from dokimi.repos.transcript import Transcript
from dokimi.scorecard import install_agents
from tests.install_test_support import M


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
