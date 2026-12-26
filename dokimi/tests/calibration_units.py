# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The data models of the intervals of a mean over units (#2312), for tests/calibration_registry.py.

Each ``draw_*`` keeps the contract of tests/calibration_models.py and goes through the function that prints the interval.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import Optional

from dokimi.eval.checklist import ChecklistReport, PointVerdict
from tests.calibration_models import Params, covers, expit, logit_delta, rng_of, task_beta_rates


# ── eval score checklist ───────────────────────────────────────────────────────────────────────────────────────────

def _verdict(score: float) -> PointVerdict:
    """The two replies behind a point score: 1 covered, 0 absent, 0.5 when the polarities disagree."""
    return PointVerdict("p", covered=score > 0, absent=score < 1)


def _points(rng: random.Random, rate: float, k: int, half: float) -> list[PointVerdict]:
    return [_verdict(0.5 if rng.random() < half else float(rng.random() < rate)) for _ in range(k)]


def checklist_report(rows: Sequence[dict[str, Sequence[float]]]) -> ChecklistReport:
    """A report of point scores: one ``{arm: scores}`` a question, against the arm ``base``."""
    return ChecklistReport("j", "base", {f"q{i}": {arm: [_verdict(s) for s in scores] for arm, scores in row.items()}
                                         for i, row in enumerate(rows)})


def draw_checklist_coverage(p: Params, seed: int) -> Optional[bool]:
    """``coverage`` holds the mean rate: Beta question rates of correlation ``rho``, ``points`` a question."""
    rng = rng_of("cov", p, seed)
    rates = task_beta_rates(rng, p["n"], p["rate"], p["rho"])
    report = ChecklistReport("j", "base", {f"q{i}": {"base": _points(rng, r, p["points"], p["half"])}
                                           for i, r in enumerate(rates)})
    ci = report.summary()["arms"]["base"]["coverage"]
    return covers(ci["lo"], ci["hi"], 0.5 * p["half"] + (1 - p["half"]) * p["rate"])


def draw_checklist_delta(p: Params, seed: int) -> Optional[bool]:
    """``vs_baseline.delta`` holds the population delta of question logits N(logit(base), 1.5) shifted by ``effect``."""
    rng, lb = rng_of("covd", p, seed), math.log(p["base"] / (1 - p["base"]))
    report = ChecklistReport("j", "base")
    for i in range(p["n"]):
        z = lb + rng.gauss(0, 1.5)
        report.verdicts[f"q{i}"] = {"base": _points(rng, expit(z), p["points"], p["half"]),
                                    "arm": _points(rng, expit(z + p["effect"]), p["points"], p["half"])}
    ci = report.summary()["arms"]["arm"]["vs_baseline"]["delta"]
    return covers(ci["lo"], ci["hi"], (1 - p["half"]) * logit_delta(p["base"], p["effect"]))
