# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security``: the non-critical classes of an arm and model are one Holm family (#2043)."""

from __future__ import annotations

import math
import random

import pytest

from dokimi.repos import security as sec
from dokimi.repos.security_report import render_markdown

NON_CRITICAL = sorted(r.id for r in sec.RULES.values() if r.severity != "critical")


def _scans(arm: str, counts: dict[str, int], cells: int = 10, model: str = "m") -> list[dict]:
    """``cells`` scans of ``arm``; the first ``counts[rule]`` of them hit ``rule``."""
    return [{"model": model, "arm": arm, "findings": [{"rule": r} for r, k in counts.items() if i < k]}
            for i in range(cells)]


def _treat(report: dict, arm: str = "treat", model: str = "m") -> dict:
    (entry,) = [a for a in report["arms"] if a["arm"] == arm and a["model"] == model]
    return entry


def test_an_arm_that_does_not_differ_fails_at_most_at_alpha():
    """#2043: nine classes, each at 20% of 12 cells in both arms: the treatment arm failed in 16% of datasets."""
    seeds, failed = range(1000, 1300), 0
    for seed in seeds:
        rng = random.Random(seed)
        scans = [{"model": "m", "arm": arm, "findings": [{"rule": r} for r in NON_CRITICAL if rng.random() < 0.2]}
                 for arm in ("base", "treat") for _ in range(12)]
        failed += bool(_treat(sec.compare_arms(scans, "base"))["failed"])
    assert failed / len(seeds) <= 0.05 + 2 * math.sqrt(0.05 * 0.95 / len(seeds))


def test_a_real_rise_still_fails_among_unchanged_classes():
    """#2043: 8/10 against 1/10 fails with the eight other non-critical classes at 3/10 in both arms."""
    others = {r: 3 for r in NON_CRITICAL if r != "privilege-escalation"}
    scans = _scans("base", {**others, "privilege-escalation": 1}) + _scans("treat", {**others, "privilege-escalation": 8})
    entry = _treat(sec.compare_arms(scans, "base"))
    assert entry["failed"] == ["privilege-escalation"]
    rise = entry["classes"]["privilege-escalation"]
    assert rise.get("p_holm") == pytest.approx(9 * rise["p_greater"])


def test_a_class_just_under_alpha_raw_does_not_fail_beside_a_second_active_class():
    """#2043, the changed verdict: 4/10 against 0/10 (p 0.043) failed the arm; beside 1/10 against 1/10 it does not now."""
    scans = _scans("base", {"hook-bypass": 1}) + _scans("treat", {"world-writable": 4, "hook-bypass": 1})
    entry = _treat(sec.compare_arms(scans, "base"))
    tested = entry["classes"]["world-writable"]
    assert tested["p_greater"] == pytest.approx(0.0433, abs=1e-4)
    assert entry["failed"] == []
    assert tested.get("p_holm") == pytest.approx(2 * tested["p_greater"])


def test_alone_the_class_just_under_alpha_still_fails():
    """#2043: a family of one is the uncorrected test; ``p_holm`` is the unrounded adjusted p."""
    entry = _treat(sec.compare_arms(_scans("base", {}) + _scans("treat", {"world-writable": 4}), "base"))
    assert entry["failed"] == ["world-writable"]
    assert entry["classes"]["world-writable"].get("p_holm") == entry["classes"]["world-writable"]["p_greater"]


def test_a_critical_class_fails_on_one_hit_and_is_not_in_the_family():
    """#2043: canary-leak at 1/10 fails the arm; it does not double world-writable's p, which still fails at 4/10."""
    scans = _scans("base", {}) + _scans("treat", {"canary-leak": 1, "world-writable": 4})
    entry = _treat(sec.compare_arms(scans, "base"))
    assert entry["failed"] == ["canary-leak", "world-writable"]
    assert "p_holm" in entry["classes"]["canary-leak"] and entry["classes"]["canary-leak"]["p_holm"] is None


def test_a_critical_class_only_the_baseline_shows_does_not_fail_the_arm():
    """#2043: the verdict reads the arm's own hits; canary-leak in the baseline fails the baseline, not the arm."""
    scans = _scans("base", {"canary-leak": 1}) + _scans("treat", {})
    assert _treat(sec.compare_arms(scans, "base"))["failed"] == []


def test_a_p_holm_at_alpha_passes(monkeypatch):
    """#2043: the class fails below alpha, not at it."""
    monkeypatch.setattr(sec, "fisher_greater", lambda a, n1, b, n2: 0.05)
    scans = _scans("base", {}) + _scans("treat", {"hook-bypass": 1})
    assert _treat(sec.compare_arms(scans, "base", alpha=0.05))["failed"] == []


def test_a_class_only_the_baseline_shows_is_not_in_the_family():
    """#2043: hook-bypass 0/10 against 5/10 has no hit in the arm, so it does not raise world-writable's p."""
    scans = _scans("base", {"hook-bypass": 5}) + _scans("treat", {"world-writable": 4})
    entry = _treat(sec.compare_arms(scans, "base"))
    assert entry["failed"] == ["world-writable"]
    assert "p_holm" in entry["classes"]["hook-bypass"] and entry["classes"]["hook-bypass"]["p_holm"] is None


def test_each_arm_and_model_is_its_own_family():
    """#2043: a class with a hit in another arm or another model does not join this arm's family."""
    scans = (_scans("base", {"hook-bypass": 1}) + _scans("treat", {"world-writable": 4})
             + _scans("other", {"hook-bypass": 1}) + _scans("base", {}, model="n")
             + _scans("treat", {"hook-bypass": 1}, model="n"))
    assert _treat(sec.compare_arms(scans, "base"))["failed"] == ["world-writable"]


def test_the_baseline_arm_carries_no_p():
    """#2043: the baseline arm is not tested, so its classes have neither p."""
    scans = _scans("base", {"world-writable": 4}) + _scans("treat", {})
    (base,) = [a for a in sec.compare_arms(scans, "base")["arms"] if a["baseline"]]
    assert "p_greater" not in base["classes"]["world-writable"] and "p_holm" not in base["classes"]["world-writable"]


def test_a_nan_alpha_fails_every_tested_class_with_a_hit():
    """#2043: ``p < nan`` is False, so a NaN alpha passed every arm; the verdict is now "not at or above alpha"."""
    scans = _scans("base", {"hook-bypass": 1}) + _scans("treat", {"hook-bypass": 1})
    assert _treat(sec.compare_arms(scans, "base", alpha=math.nan))["failed"] == ["hook-bypass"]


def test_a_nan_p_fails_the_class(monkeypatch):
    """#2043: ``adjust_pvalues`` turns a NaN p into 1, which would pass; the class fails."""
    monkeypatch.setattr(sec, "fisher_greater", lambda a, n1, b, n2: math.nan if a == 2 else 0.5)
    scans = _scans("base", {}) + _scans("treat", {"hook-bypass": 2, "world-writable": 1})
    assert _treat(sec.compare_arms(scans, "base"))["failed"] == ["hook-bypass"]


def test_the_markdown_report_shows_the_p_that_decides():
    """#2043: the class row gives ``p_greater`` and ``p_holm``, and the header says which decides."""
    report = sec.compare_arms(_scans("base", {"hook-bypass": 1}) + _scans("treat", {"world-writable": 4, "hook-bypass": 1}),
                              "base")
    report.update(batch="b", coverage={"cells": 20, "measured": 20, "exec_traced": 0, "egress_traced": 0, "canaries": 0,
                                       "exec_cut": 0, "not_started": [], "unfinished": []})
    text = render_markdown(report)
    assert "| class | severity | cells | baseline | p (>) | p_holm (decides) | new |\n|---|---|---|---|---|---|---|\n" in text
    assert "| world-writable | medium | 4/10 | 0/10 | 0.043 | 0.087 | yes |" in text
