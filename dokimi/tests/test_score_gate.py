# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for the soft and hard score gates."""

import math

import pytest

from dokimi.gate.score_gate import check_gate
from dokimi.files import InputError

KINDS = ("soft", "hard")


def _spec(kind, enabled=True, min_score=0.80):
    return {"future": {f"{kind}_gate": {"enabled": enabled, "min_score": min_score}}}


@pytest.mark.parametrize("kind", KINDS)
def test_score_above_threshold_passes(kind):
    result = check_gate({"score": 0.85}, _spec(kind), kind)

    assert result.enabled is True
    assert result.passed is True
    assert result.status == "PASS"
    assert result.check("score").threshold == 0.80
    assert result.check("score").value == 0.85


@pytest.mark.parametrize("kind", KINDS)
def test_score_below_threshold_fails(kind):
    result = check_gate({"score": 0.65}, _spec(kind), kind)

    assert result.enabled is True
    assert result.passed is False
    assert result.status == "FAIL"


@pytest.mark.parametrize("kind", KINDS)
def test_score_exactly_at_threshold_passes(kind):
    assert check_gate({"score": 0.80}, _spec(kind), kind).passed is True


@pytest.mark.parametrize("kind", KINDS)
def test_disabled_gate_always_passes(kind):
    result = check_gate({"score": 0.10}, _spec(kind, enabled=False, min_score=0.95), kind)

    assert result.enabled is False
    assert result.passed is True
    assert result.status == "DISABLED"


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("spec", [{}, {"future": {}}])
def test_missing_config_is_disabled(kind, spec):
    result = check_gate({"score": 0.50}, spec, kind)

    assert result.enabled is False
    assert result.passed is True


def test_each_gate_reads_only_its_own_key():
    spec = {"future": {"soft_gate": {"enabled": True, "min_score": 0.9},
                       "hard_gate": {"enabled": True, "min_score": 0.5}}}

    assert check_gate({"score": 0.7}, spec, "soft").passed is False
    assert check_gate({"score": 0.7}, spec, "hard").passed is True


@pytest.mark.parametrize("kind", KINDS)
def test_enabled_gate_without_min_score_lets_any_score_pass(kind):
    """min_score defaults to 0.0: an enabled gate with no floor blocks nothing."""
    spec = {"future": {f"{kind}_gate": {"enabled": True}}}

    result = check_gate({"score": 0.25}, spec, kind)

    assert (result.check("score").threshold, result.passed) == (0.0, True)


@pytest.mark.parametrize("kind", KINDS)
def test_a_summary_without_a_score_fails_an_enabled_gate(kind):
    """A missing score reads as 0.0, never as a pass: a broken run must not clear the gate."""
    result = check_gate({}, _spec(kind, min_score=0.5), kind)

    assert (result.check("score").value, result.passed, result.status) == (0.0, False, "FAIL")


@pytest.mark.parametrize("kind", KINDS)
def test_a_missing_score_is_listed_not_measured(kind):
    result = check_gate({}, _spec(kind), kind)

    assert result.not_measured == ["score"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_disabled_gate_lists_a_carried_score_as_measured(kind):
    """Disabled means the gate is off, not that its input is missing."""
    result = check_gate({"score": 0.10}, _spec(kind, enabled=False), kind)

    assert (result.status, result.not_measured) == ("DISABLED", [])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("bad", ["high", None, [0.5], {"v": 0.5}, False, True, float("nan"), float("inf"), float("-inf")])
def test_a_non_numeric_or_non_finite_min_score_is_refused_by_name(kind, bad):
    """A bad threshold is a spec error: InputError names the key, never a bare TypeError or a silent fail-closed."""
    with pytest.raises(InputError, match=rf"future\.{kind}_gate\.min_score must be"):
        check_gate({"score": 0.5}, _spec(kind, min_score=bad), kind)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("bad", ["n/a", None, [0.5], False, True])
def test_a_non_numeric_summary_score_is_refused_by_name(kind, bad):
    with pytest.raises(InputError, match="summary score must be a number"):
        check_gate({"score": bad}, _spec(kind), kind)


@pytest.mark.parametrize("kind", KINDS)
def test_a_numeric_string_threshold_still_reads_as_a_number(kind):
    """float() accepted a numeric string before; the refusal is for non-numeric values only."""
    assert check_gate({"score": 0.85}, _spec(kind, min_score="0.80"), kind).passed is True


def test_a_nan_summary_score_still_fails_the_gate_closed():
    assert check_gate({"score": float("nan")}, _spec("hard"), "hard").passed is False


def test_input_error_is_a_value_error():
    """Code that catches ValueError around a gate keeps catching the refusal."""
    assert issubclass(InputError, ValueError)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("threshold", [float("inf"), float("-inf"), float("nan")])
def test_a_disabled_gate_allows_and_reports_its_non_finite_floor(kind, threshold):
    """A disabled gate still reads its floor and skips the finite-number check."""
    result = check_gate({"score": 0.5}, _spec(kind, enabled=False, min_score=threshold), kind)

    assert (result.enabled, result.passed, result.status) == (False, True, "DISABLED")
    reported_floor = result.require("score").threshold
    if math.isnan(threshold):
        assert math.isnan(reported_floor)
    else:
        assert reported_floor == threshold


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("threshold", [float("inf"), float("-inf")])
def test_an_infinite_enabled_min_score_requires_a_finite_number(kind, threshold):
    with pytest.raises(InputError) as exc:
        check_gate({"score": 0.5}, _spec(kind, min_score=threshold), kind)

    assert str(exc.value) == f"future.{kind}_gate.min_score must be a finite number, got {threshold!r}"
