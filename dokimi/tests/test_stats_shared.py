# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One eval-side bootstrap and one paired delta (eval/stats.py).

The tool-preference group CIs are ``eval.unit_interval``'s over one share, or one pair of shares, per group (the percentile
bootstrap covered 69-92% at 3-12 groups); these tests pin the wiring, the bounds and the golden values. Novelty's atom-clustered
``clustered_ci`` is ``eval.proportion_ci.clopper_pearson`` at an effective sample size, so with one probe per atom it is the
Clopper-Pearson interval over the atoms. The resampler inventory matches functions by name ("bootstrap" or
"boot"), so it does not see a resampler under another name.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import dokimi
from dokimi.eval import arm_runner, proportion_ci
from dokimi.eval import stats
from dokimi.eval.unit_interval import share_ci, share_delta_ci
from dokimi.novelty.controls import clustered_ci
from dokimi.records import BASELINE, CONTEXT
from dokimi.tool_preference import _estimate as group_estimate

PKG = Path(dokimi.__file__).parent


def test_the_group_estimate_is_the_shared_interval_over_the_groups():
    groups = [(i * 0.37) % 1 for i in range(30)]
    shared = share_ci(groups)
    out = group_estimate(shared)
    assert out == {"mean": shared["mean"], "ci95": [shared["lo"], shared["hi"]], "n_groups": 30}
    assert shared["method"] == "clopper_pearson"
    assert out["ci95"] == [0.3115, 0.6855]


def test_the_interval_of_three_groups_is_wider_than_their_range_and_inside_the_bounds():
    # The percentile bootstrap of these three shares was [0.2, 0.9], the sample's own min and max, printed as 95%.
    groups = [0.2, 0.5, 0.9]
    assert group_estimate(share_ci(groups)) == {"mean": 0.5333, "ci95": [0.0478, 0.9693], "n_groups": 3}
    # A difference of two shares runs over [-1, 1]: the lower end is not clipped at 0.
    effects = group_estimate(share_delta_ci(groups, [0.0] * 3))
    assert effects["ci95"] == [-0.4616, 0.949]
    assert effects["ci95"][0] < 0.0 < effects["mean"] < effects["ci95"][1] and effects["ci95"][1] - effects["ci95"][0] > 0.9 - 0.2


def test_novelty_clustered_ci_is_the_shared_clopper_pearson_when_each_atom_has_one_probe():
    # One probe per atom: the effective size is the atom count, so the interval is clopper_pearson's over the atoms.
    values = [float((i * 7) % 10 < 4) for i in range(40)]
    shared = proportion_ci.clopper_pearson(sum(values), len(values))
    assert clustered_ci({f"a{i}": [v] for i, v in enumerate(values)}) == [round(shared[0], 4), round(shared[1], 4)]


def test_the_group_estimate_of_nothing_of_one_group_and_of_no_change():
    assert group_estimate(share_ci([])) == {"mean": None, "ci95": None, "n_groups": 0}
    assert group_estimate(share_ci([0.5])) == {"mean": 0.5, "ci95": [0.0004, 0.9996], "n_groups": 1}
    assert group_estimate(share_delta_ci([0.5] * 3, [0.5] * 3)) == {"mean": 0.0, "ci95": None, "n_groups": 3}


def test_paired_delta_is_the_rounded_mean_of_the_complete_pairs_only():
    evals = [
        {
            "question_id": "q1",
            "question_text": "Q1?",
            BASELINE: {"aggregate": 40},
            CONTEXT: {"aggregate": 70},
        },
        {
            "question_id": "q2",
            "question_text": "Q2?",
            BASELINE: {"aggregate": 50},
            CONTEXT: {"aggregate": 55},
        },
        # Scored by the baseline only: must not enter the delta.
        {"question_id": "q3", "question_text": "Q3?", BASELINE: {"aggregate": 90}, CONTEXT: None},
    ]
    assert stats.paired_delta(evals, BASELINE, CONTEXT) == 17.5
    assert stats.paired_delta(evals, BASELINE, BASELINE) == 0.0
    assert stats.paired_delta([], BASELINE, CONTEXT) is None


def test_paired_delta_agrees_with_paired_summary_before_rounding():
    evals = [
        {
            "question_id": f"q{i}",
            "question_text": "Q?",
            BASELINE: {"aggregate": 10 * i},
            CONTEXT: {"aggregate": 10 * i + (i % 3)},
        }
        for i in range(1, 8)
    ]
    summary = stats.paired_summary(evals)
    assert stats.paired_delta(evals, BASELINE, CONTEXT) == round(summary.delta_mean, 1)


def test_the_arm_runner_reads_the_delta_from_the_stats_module():
    assert arm_runner.arm_stats.paired_delta is stats.paired_delta


def _bootstrap_definitions() -> set[tuple[str, str]]:
    """Every function in the package whose name says it resamples."""
    found: set[tuple[str, str]] = set()
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                "bootstrap" in node.name or node.name.lstrip("_") == "boot"
            ):
                found.add((path.relative_to(PKG).as_posix(), node.name))
    return found


def test_no_second_resampler_named_bootstrap_or_boot():
    # A new resampler must be added here on purpose, after checking it cannot be a call to eval.stats.bootstrap_ci.
    # bootstrap_statistics is the one RNG draw of the eval side; bootstrap_ci calls it.
    assert _bootstrap_definitions() == {
        ("eval/stats.py", "bootstrap_ci"),
        ("eval/stats.py", "bootstrap_statistics"),
        # The components layer cannot import eval.stats (see test_import_architecture).
        ("gate/trace_gate.py", "bootstrap_ci"),
    }


@pytest.mark.parametrize("module", ["eval/arm_summary.py", "repos/compare.py"])
def test_no_module_redefines_paired_delta_or_paired_summary(module):
    tree = ast.parse((PKG / module).read_text(encoding="utf-8"))
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "paired_delta" not in names
    assert "paired_summary" not in names
