# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for critical bands enforcement."""

import pytest
from dokimi.gate.critical_bands import check_critical_bands


def _rows(result):
    """Each band as (condition, threshold, actual, violated), in spec order."""
    return [(c.name, c.threshold, c.value, not c.passed) for c in result.checks]


def test_critical_bands_pass():
    """All conditions met → no violations."""
    spec = {
        "critical_bands": {
            "fail_on": [
                {"condition": "score_below", "value": 0.60},
                {"condition": "coverage_below", "value": 0.70},
            ]
        }
    }
    summary = {"score": 0.75, "coverage": 0.80, "freshness_lite": 1.0, "readability": 1.0}

    result = check_critical_bands(summary, spec)

    assert result.enabled is True
    assert result.passed is True
    assert not result.blocking


def test_critical_bands_violation():
    """Condition violated → blocking."""
    spec = {
        "critical_bands": {
            "fail_on": [
                {"condition": "score_below", "value": 0.60},
                {"condition": "coverage_below", "value": 0.70},
            ]
        }
    }
    summary = {"score": 0.55, "coverage": 0.65, "freshness_lite": 1.0, "readability": 1.0}

    result = check_critical_bands(summary, spec)

    assert result.blocking
    assert not result.passed
    assert len(result.failures) == 2


def test_critical_bands_exactly_at_threshold():
    """Value exactly at threshold → NOT violated."""
    spec = {
        "critical_bands": {
            "fail_on": [{"condition": "score_below", "value": 0.60}]
        }
    }
    summary = {"score": 0.60, "coverage": 1.0, "freshness_lite": 1.0, "readability": 1.0}

    result = check_critical_bands(summary, spec)

    assert result.passed


def test_critical_bands_disabled():
    """No fail_on list → disabled."""
    spec = {"critical_bands": {}}
    summary = {"score": 0.10, "coverage": 0.10, "freshness_lite": 0.0, "readability": 0.0}

    result = check_critical_bands(summary, spec)

    assert result.enabled is False
    assert result.passed


def test_critical_bands_unknown_condition():
    """Unknown condition → ValueError."""
    spec = {
        "critical_bands": {
            "fail_on": [{"condition": "typo_below", "value": 0.5}]
        }
    }
    summary = {"score": 0.70}

    with pytest.raises(ValueError, match="Unknown critical_bands condition"):
        check_critical_bands(summary, spec)


def test_critical_bands_missing_condition_key():
    """Missing 'condition' key → ValueError."""
    spec = {
        "critical_bands": {
            "fail_on": [{"value": 0.5}]
        }
    }
    summary = {"score": 0.70}

    with pytest.raises(ValueError, match="missing 'condition' key"):
        check_critical_bands(summary, spec)


def test_critical_bands_non_dict_entry():
    """Non-dict entry → ValueError."""
    spec = {
        "critical_bands": {
            "fail_on": ["score_below"]
        }
    }
    summary = {"score": 0.70}

    with pytest.raises(ValueError, match="must be mappings"):
        check_critical_bands(summary, spec)


def test_critical_bands_all_conditions():
    """Test all 4 supported conditions."""
    spec = {
        "critical_bands": {
            "fail_on": [
                {"condition": "score_below", "value": 0.80},
                {"condition": "coverage_below", "value": 0.75},
                {"condition": "freshness_below", "value": 0.70},
                {"condition": "readability_below", "value": 0.65},
            ]
        }
    }
    summary = {"score": 0.60, "coverage": 0.60, "freshness_lite": 0.60, "readability": 0.60}

    result = check_critical_bands(summary, spec)

    assert len(result.checks) == 4
    assert all(not c.passed for c in result.checks)


# condition -> the summary key it reads
_CONDITION_KEYS = [
    ("score_below", "score"),
    ("coverage_below", "coverage"),
    ("freshness_below", "freshness_lite"),
    ("readability_below", "readability"),
]


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_each_condition_reads_its_own_summary_key(condition, key):
    """Only the named key is in the summary: a condition that read another key
    would see the 0.0 default and report a violation."""
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.5}]}}

    result = check_critical_bands({key: 0.9}, spec)

    assert _rows(result) == [(condition, 0.5, 0.9, False)]
    assert result.passed


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_each_condition_is_strictly_below(condition, key):
    """"below" is strict for every condition, not just score_below."""
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.7}]}}

    at = check_critical_bands({key: 0.7}, spec)
    under = check_critical_bands({key: 0.69}, spec)

    assert _rows(at) == [(condition, 0.7, 0.7, False)]
    assert _rows(under) == [(condition, 0.7, 0.69, True)]


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_a_missing_metric_reads_as_zero_and_violates(condition, key):
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.1}]}}

    result = check_critical_bands({}, spec)

    assert _rows(result) == [(condition, 0.1, 0.0, True)]
    assert not result.passed


def test_a_band_without_a_value_has_a_zero_floor():
    """No ``value`` means a 0.0 floor, which no score in [0, 1] is below."""
    spec = {"critical_bands": {"fail_on": [{"condition": "score_below"}]}}

    result = check_critical_bands({"score": 0.0}, spec)

    assert _rows(result) == [("score_below", 0.0, 0.0, False)]


@pytest.mark.parametrize(
    "spec",
    [{}, {"critical_bands": {}}, {"critical_bands": {"fail_on": []}}],
    ids=["no-key", "no-fail_on", "empty-fail_on"],
)
def test_no_bands_means_the_gate_is_disabled(spec):
    """A spec with no band, or an empty list, is disabled and reports nothing."""
    result = check_critical_bands({"score": 0.0}, spec)

    assert (result.enabled, result.checks, result.passed) == (False, [], True)


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_a_nan_metric_is_a_violation(condition, key):
    """NaN compares false with every threshold, so it used to pass the gate silently."""
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.5}]}}

    result = check_critical_bands({key: float("nan")}, spec)

    assert [not c.passed for c in result.checks] == [True]
    assert not result.passed


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_a_none_metric_raises_naming_the_metric(condition, key):
    """None is not a number the gate can judge: fail loudly with the condition and key."""
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.5}]}}

    with pytest.raises(ValueError, match=f"{condition}.*{key}"):
        check_critical_bands({key: None}, spec)


@pytest.mark.parametrize("value", [float("nan"), "nan", float("inf"), "-inf", "1e999", True, "high", None, [0.5]])
def test_a_band_that_is_not_a_finite_number_is_refused_with_its_key(value):
    """#1778: a NaN band is below nothing, so no metric ever violated it: the band is refused, not read."""
    spec = {"critical_bands": {"fail_on": [
        {"condition": "score_below", "value": 0.5}, {"condition": "coverage_below", "value": value}]}}

    with pytest.raises(ValueError, match=r"critical_bands\.fail_on\[1\]\.value must be a (finite )?number"):
        check_critical_bands({"score": 0.9, "coverage": 0.9}, spec)


@pytest.mark.parametrize(("value", "violated"), [(0.6, True), ("0.6", True), (0, False), (1, True), (0.0, False)])
def test_a_finite_band_is_still_compared(value, violated):
    """#1778: the refusal of a non-finite band leaves a finite one compared as before."""
    spec = {"critical_bands": {"fail_on": [{"condition": "score_below", "value": value}]}}

    result = check_critical_bands({"score": 0.5}, spec)

    assert (not result.checks[0].passed, result.checks[0].threshold) == (violated, float(value))


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_a_missing_metric_is_listed_not_measured(condition, key):
    """The 0.0 default is not a measurement: the band says so, so the verdict is not read as a measured PASS."""
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.0}]}}

    result = check_critical_bands({}, spec)

    assert (result.not_measured, result.status) == ([condition], "NOT MEASURED")


@pytest.mark.parametrize(("condition", "key"), _CONDITION_KEYS)
def test_a_carried_metric_is_measured(condition, key):
    spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": 0.5}]}}

    assert check_critical_bands({key: 0.9}, spec).not_measured == []


def test_a_missing_band_is_listed_even_when_another_band_was_measured():
    """A measured band makes the verdict a measured PASS; the missing one is still listed, not hidden."""
    spec = {"critical_bands": {"fail_on": [
        {"condition": "coverage_below", "value": 0.5},
        {"condition": "freshness_below", "value": 0.0},
    ]}}

    result = check_critical_bands({"coverage": 0.9}, spec)

    assert (result.not_measured, result.status) == (["freshness_below"], "PASS")
