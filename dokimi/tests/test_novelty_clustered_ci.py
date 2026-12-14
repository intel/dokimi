# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The novelty ``ci95`` / ``ci95_added`` interval holds the true rate at 95% (#1589).

``novelty.controls.clustered_ci`` docstring: a Korn-Graubard interval at the atom-clustered effective
sample size, with one probe per atom exactly the Clopper-Pearson interval over the atoms.
"""

from __future__ import annotations

import math

import pytest

from dokimi.eval import proportion_ci, stats
from dokimi.novelty import controls
from dokimi.novelty.controls import clustered_ci

scipy_stats = pytest.importorskip("scipy.stats")


def _one_probe_coverage(atoms: int, rate: float) -> float:
    """Exact probability over the hit counts that the interval of one probe per atom holds ``rate``."""
    total = 0.0
    for hits in range(atoms + 1):
        lo, hi = clustered_ci({f"a{i}": [1.0 if i < hits else 0.0] for i in range(atoms)})
        if lo <= rate <= hi:
            total += math.comb(atoms, hits) * rate ** hits * (1 - rate) ** (atoms - hits)
    return total


@pytest.mark.parametrize("atoms,rate", [(5, 0.1), (6, 0.3)])
def test_one_probe_per_atom_covers_the_true_rate_at_95_percent(atoms, rate):
    # The percentile bootstrap held the rate in about 40% (5 atoms, 0.1) and 81% (6 atoms, 0.3).
    assert _one_probe_coverage(atoms, rate) >= 0.95


def test_every_probe_a_miss_still_bounds_the_rate_above_zero():
    # Five atoms of three misses: the bootstrap printed [0.0, 0.0].
    lo, hi = clustered_ci({f"a{i}": [0.0] * 3 for i in range(5)})
    assert lo == 0.0 and hi > 0.3


# Three probes per atom with spread: the effective size is below the 18 probes.
SPREAD = {"a": [1.0, 1.0, 0.0], "b": [0.0, 0.0, 0.0], "c": [1.0, 0.0, 0.0], "d": [1.0, 1.0, 1.0],
          "e": [0.0, 0.0, 1.0], "f": [0.0, 0.0, 0.0]}


def test_the_degrees_of_freedom_factor_widens_the_interval_of_several_probes_per_atom(monkeypatch):
    adjusted = clustered_ci(SPREAD)
    assert adjusted == [0.0696, 0.8062]
    monkeypatch.setattr(controls, "student_t_ppf", lambda q, df: None)
    lo, hi = clustered_ci(SPREAD)
    assert adjusted[0] < lo and hi < adjusted[1]


@pytest.mark.parametrize("successes,trials", [(0, 5), (1, 5), (4, 5), (5, 5), (0, 1), (7, 20)])
def test_clopper_pearson_matches_scipy_exact_binomial(successes, trials):
    ref = scipy_stats.binomtest(successes, trials).proportion_ci(method="exact")
    assert proportion_ci.clopper_pearson(successes, trials) == pytest.approx((ref.low, ref.high), abs=1e-12)


def test_clopper_pearson_of_no_trial_bounds_nothing():
    assert proportion_ci.clopper_pearson(0, 0) == (0.0, 1.0)


def test_clopper_pearson_without_scipy_is_wilson_at_the_same_counts(monkeypatch):
    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    assert proportion_ci.clopper_pearson(3, 5) == pytest.approx(stats.wilson(0.6, 5), abs=1e-12)
    assert proportion_ci.student_t_ppf(0.975, 4) is None


def test_clopper_pearson_falls_back_to_wilson_when_scipy_will_not_load(monkeypatch):
    def broken():
        raise ImportError("libopenblas")

    monkeypatch.setattr(stats, "_sp_stats", broken)
    assert proportion_ci.clopper_pearson(3, 5) == pytest.approx(stats.wilson(0.6, 5), abs=1e-12)
    assert proportion_ci.student_t_ppf(0.975, 4) is None
