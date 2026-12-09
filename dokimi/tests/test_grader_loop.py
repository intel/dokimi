# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What the panel's grader loop owes its votes that the single judge already had (#229 P1-4).

``tests/test_grader_characterization.py`` pins what the shared loop sends; these pin the
two panel defects #229 lists: panelists with the same request sharing one sample, and a
panel that records no usage.
"""

from __future__ import annotations

import json

import pytest

from dokimi import caching
from dokimi.eval.panel import SCORE_FIELDS, JudgeConfig, JudgePanel


def _reply(score: int) -> str:
    return json.dumps({"reasoning": "r", **{k: score for k in SCORE_FIELDS}})


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(caching.RESPONSE_CACHE_ENV, str(tmp_path))
    return tmp_path


def _expert(model: str = "gpt-x") -> JudgeConfig:
    return JudgeConfig(role="technical_expert", model=model, provider="openai")


def _aggregates(panel: JudgePanel) -> list:
    return sorted(v.aggregate for v in panel.evaluate("q", "a", "L").votes)


def test_two_panelists_of_one_role_are_two_samples_with_the_cache_on(provider_calls, cache_dir):
    # #229 P1-4: "two samples of one role would share a cache entry". Each must be its own draw,
    # so the first run asks both and a rerun replays both, not one reply as two votes.
    provider_calls.push(_reply(40), _reply(80))
    panel = JudgePanel(judges=[_expert(), _expert()], concurrency=1)
    assert _aggregates(panel) == [40.0, 80.0]
    assert len(provider_calls.calls) == 2

    provider_calls.reset()
    assert _aggregates(JudgePanel(judges=[_expert(), _expert()], concurrency=1)) == [40.0, 80.0]
    assert provider_calls.calls == []


def test_panelists_with_different_requests_keep_draw_zero(provider_calls, cache_dir):
    # Another model, role or sampling is another request: its cache entry is its own at draw 0, as
    # before, so a cache written by an earlier panel still replays.
    panel = JudgePanel(judges=[_expert(), _expert("gpt-y"),
                               JudgeConfig(role="doc_reviewer", model="gpt-x", provider="openai"),
                               JudgeConfig(role="technical_expert", model="gpt-x", provider="openai",
                                           temperature=0.0),
                               _expert()])
    assert [j.draw for j in panel.judges] == [0, 0, 0, 0, 1]
