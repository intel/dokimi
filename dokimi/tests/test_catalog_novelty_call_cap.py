# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`catalog novelty --max-calls`: a sweep on a provider with no price is capped by calls, and `--max-usd` on a
CLI provider is refused before any call."""

from __future__ import annotations


import pytest

from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost as novelty_cost
from dokimi.files import InputError
from tests.test_catalog_novelty import _root, _rows, _sweep
from tests.test_novelty_analyze import _scripted


@pytest.fixture
def unpriced(monkeypatch):
    """Every call answers as the scripted model does and reports no price, as a CLI login does."""
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    base = _scripted("informed")
    made: list[str] = []

    def transport(prompt, system):
        made.append(prompt)
        return base(prompt, system)[0], UsageRecord(cost_usd=None)

    real_client = novelty_cost.client

    def fake_client(*args, **kwargs):
        client = real_client(*args, **kwargs)
        client.transport = transport
        return client

    monkeypatch.setattr(novelty_cost, "client", fake_client)
    return made


def test_max_calls_caps_an_unpriced_sweep(tmp_path, unpriced, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        _sweep(_root(tmp_path), out, "--max-calls", "3", "--jobs", "1")
    assert len(unpriced) == 3  # no call past the cap, and no stop for the missing price
    rows = _rows(out / "sweep.jsonl")
    assert rows[0]["status"] == "partial" and rows[0]["reason"] == "call_cap"
    assert len(rows) == 1  # the second skill never started: the run's calls were spent
    assert "# budget 3 calls for the whole run" in capsys.readouterr().err


def test_a_sweep_needs_a_usd_or_a_call_cap(tmp_path, unpriced):
    with pytest.raises(InputError, match="--max-calls"):
        _sweep(_root(tmp_path), tmp_path / "out")
    assert unpriced == []


def test_max_usd_on_a_cli_provider_is_refused_before_any_call(tmp_path, unpriced):
    argv_extra = ("--model", "claude-cli/sonnet", "--judge-model", "claude-cli/haiku", "--max-usd", "5")
    with pytest.raises(InputError, match="cannot be enforced on claude-cli"):
        _sweep(_root(tmp_path), tmp_path / "out", *argv_extra)
    assert unpriced == []
    assert not (tmp_path / "out" / "sweep.jsonl").exists()


def test_an_unpriced_sweep_does_not_report_its_spend_as_zero(tmp_path, unpriced, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        _sweep(_root(tmp_path), out, "--max-calls", "3", "--jobs", "1")
    assert _rows(out / "sweep.jsonl")[0]["unpriced_calls"] == 3
    assert "3 call(s) with no known price: the spend is not known" in capsys.readouterr().out
