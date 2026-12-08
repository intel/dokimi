# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reward of one BenchFlow rollout ``result.json``: a finite number in [0, 1], else none (#1778)."""

from __future__ import annotations

from typing import Any, Optional

from dokimi.measure import as_float


def read_reward(result: dict[str, Any]) -> tuple[Optional[float], Optional[str]]:
    """``(reward, why)`` from ``rewards.reward`` of a rollout and its ``scoring``.

    A reward that is a number but not a finite one in [0, 1] (``NaN``, an infinity, a 7.5, a -1) is no reward:
    ``why`` says which value, in the words of the Harbor reader of a verifier's reward. A boolean, a string or a
    missing key is no reward and has no ``why``. BenchFlow's own ``extract_reward``: with integrated review, a
    result whose ``scoring`` did not complete has no reward, whatever ``rewards.reward`` says.
    """
    rewards = result.get("rewards") or {}
    raw = rewards.get("reward") if isinstance(rewards, dict) else None
    scoring = result.get("scoring")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, None
    if scoring is not None and not (isinstance(scoring, dict) and scoring.get("status") == "complete"):
        return None, None
    value = as_float(raw)
    if value is None:
        return None, f"benchflow: rewards.reward is not a finite number: {repr(raw)[:50]}"
    if not 0.0 <= value <= 1.0:
        return None, f"benchflow: rewards.reward is not between 0 and 1: {repr(raw)[:50]}"
    return value, None
