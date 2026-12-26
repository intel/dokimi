# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The data models of the intervals of a mean over units (#2312), for tests/calibration_registry.py.

Each ``draw_*`` keeps the contract of tests/calibration_models.py and goes through the function that prints the interval.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from functools import lru_cache
from typing import Optional

from dokimi.eval.arms_reps import pool_reps
from dokimi.eval.checklist import ChecklistReport, PointVerdict
from dokimi.eval.cross_judge import Measure, coverage_measure, pairwise_measure
from dokimi.eval.grounding import evaluate_grounding
from dokimi.novelty.sweep import group_stats
from dokimi.tool_preference import summarize as preference_summary
from tests.calibration_models import Params, covers, expit, logit_delta, rng_of, task_beta_rates, task_rates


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


def _paired_report(rng: random.Random, p: Params) -> ChecklistReport:
    """Question logits N(logit(base), 1.5), the arm's shifted by ``effect``."""
    lb = math.log(p["base"] / (1 - p["base"]))
    report = ChecklistReport("j", "base")
    for i in range(p["n"]):
        z = lb + rng.gauss(0, 1.5)
        report.verdicts[f"q{i}"] = {"base": _points(rng, expit(z), p["points"], p["half"]),
                                    "arm": _points(rng, expit(z + p["effect"]), p["points"], p["half"])}
    return report


def _together_report(rng: random.Random, p: Params) -> ChecklistReport:
    """The baseline covers half the points of a question; the arm covers every one, at chance ``rate``, or none."""
    k = p["points"]
    base = [float(j % 2) for j in range(k)]
    return checklist_report([{"base": base, "arm": [float(rng.random() < p["rate"])] * k} for _ in range(p["n"])])


def draw_checklist_delta(p: Params, seed: int) -> Optional[bool]:
    """``vs_baseline.delta`` holds the population delta."""
    if p.get("together"):
        return _checklist_delta_together(p, seed)
    ci = _paired_report(rng_of("covd", p, seed), p).summary()["arms"]["arm"]["vs_baseline"]["delta"]
    return covers(ci["lo"], ci["hi"], (1 - p["half"]) * logit_delta(p["base"], p["effect"]))


def _checklist_delta_together(p: Params, seed: int) -> Optional[bool]:
    """``vs_baseline.delta`` where the points of an answer move together."""
    ci = _together_report(rng_of("covt", p, seed), p).summary()["arms"]["arm"]["vs_baseline"]["delta"]
    return covers(ci["lo"], ci["hi"], p["rate"] - 0.5)


# ── eval judge agreement ───────────────────────────────────────────────────────────────────────────────────────────

def pairwise_scores(scores: Sequence[int]) -> Measure:
    return pairwise_measure({"verdicts": {"arm": {f"q{i}": {"score": s} for i, s in enumerate(scores)}}}, "j", "base")


def draw_pairwise_delta(p: Params, seed: int) -> Optional[bool]:
    """A pairwise measure: each question is won with chance ``win``, lost with ``loss``; the truth is the difference."""
    rng = rng_of("cjp", p, seed)
    ci = pairwise_scores(rng.choices((1, -1, 0), (p["win"], p["loss"], 1 - p["win"] - p["loss"]), k=p["n"])).versus("arm", "base")["delta"]
    return covers(ci["lo"], ci["hi"], p["win"] - p["loss"])


def draw_coverage_delta(p: Params, seed: int) -> Optional[bool]:
    """A checklist report read as a measure: the questions of ``draw_checklist_delta``, through its written artifact."""
    if p.get("together"):
        return _coverage_delta_together(p, seed)
    report = _paired_report(rng_of("cjc", p, seed), p).to_dict()
    ci = coverage_measure(report, "j").versus("arm", "base")["delta"]
    return covers(ci["lo"], ci["hi"], logit_delta(p["base"], p["effect"]))


def _coverage_delta_together(p: Params, seed: int) -> Optional[bool]:
    """The same answers read as a measure, through the written report."""
    ci = coverage_measure(_together_report(rng_of("cjt", p, seed), p).to_dict(), "j").versus("arm", "base")["delta"]
    return covers(ci["lo"], ci["hi"], p["rate"] - 0.5)


def judged(value: float, step: int) -> float:
    """A judge's score: rounded to ``step`` and kept in 0..100."""
    return min(100.0, max(0.0, math.floor(value / step + 0.5) * float(step)))


@lru_cache(maxsize=None)
def judged_delta(mean: float, sd: float, noise: float, step: int, effect: float) -> float:
    """The population difference of two judged scores, over the question's and the judge's normal spread together."""
    spread = math.hypot(sd, noise)

    def expected(centre: float) -> float:
        cuts = [step * k for k in range(1, 100 // step + 1)]
        return step * sum(0.5 * math.erfc((c - step / 2 - centre) / spread / math.sqrt(2)) for c in cuts)

    return expected(mean + effect) - expected(mean)


def draw_score_delta(p: Params, seed: int) -> Optional[bool]:
    """A 0-100 measure: question score N(mean, sd), judge noise N(0, noise) per arm, the arm ``effect`` better."""
    rng, measure = rng_of("cja", p, seed), Measure(name="j", kind="aggregate")
    for i in range(p["n"]):
        q = rng.gauss(p["mean"], p["sd"])
        for arm, shift in (("base", 0.0), ("arm", p["effect"])):
            measure.scores[(f"q{i}", arm)] = judged(q + shift + rng.gauss(0, p["noise"]), p["step"])
    ci = measure.versus("arm", "base")["delta"]
    return covers(ci["lo"], ci["hi"], judged_delta(p["mean"], p["sd"], p["noise"], p["step"], p["effect"]))


# ── eval score grounding ───────────────────────────────────────────────────────────────────────────────────────────

def grounding_ci(tokens: Sequence[tuple[int, int]]) -> dict:
    """The aggregate of one answer per ``(found, total)`` content tokens, through the command's function."""
    answers = [{"question_id": f"q{i}", "with_docs": {"answer": " ".join(f"w{j}" for j in range(total)), "retrieved_docs": [
        {"snippet": "other " + " ".join(f"w{j}" for j in range(found))}]}} for i, (found, total) in enumerate(tokens)]
    return evaluate_grounding(answers)["summary"]["grounding_score"]


def draw_grounding(p: Params, seed: int) -> Optional[bool]:
    """The mean score: answers of ``tokens`` content tokens (4 to 60 at 0), each found at the answer's Beta rate."""
    rng = rng_of("gr", p, seed)
    totals = [p["tokens"] or rng.randint(4, 60) for _ in range(p["n"])]
    rates = task_beta_rates(rng, p["n"], p["rate"], p["rho"])
    ci = grounding_ci([(sum(rng.random() < r for _ in range(k)), k) for k, r in zip(totals, rates, strict=True)])
    return covers(ci["lo"], ci["hi"], p["rate"])


# ── catalog novelty ────────────────────────────────────────────────────────────────────────────────────────────────

def sweep_stats(new_shares: Sequence[float]) -> dict:
    """``group_stats`` of one measured row a skill; the strict share is the lenient one."""
    return group_stats([{"new_lenient": s, "new_strict": s, "usd": 0.0, "tokens": None} for s in new_shares])


def draw_sweep(p: Params, seed: int) -> Optional[bool]:
    """``known_lenient`` holds the mean known share: skills of ``probes`` probes, new to the model at the skill's Beta rate."""
    rng = rng_of("sw", p, seed)
    rates = task_beta_rates(rng, p["n"], p["rate"], p["rho"])
    ci = sweep_stats([round(sum(rng.random() < r for _ in range(p["probes"])) / p["probes"], 6) for r in rates])["known_lenient"]
    return covers(ci["lo"], ci["hi"], 1 - p["rate"])


# ── tools preference ───────────────────────────────────────────────────────────────────────────────────────────────

def preference(outcomes: Sequence[dict[tuple[str, str, str], Sequence[str]]]) -> dict:
    """The summary of one ``{(factor, treated twin, first twin): outcomes}`` a group."""
    items, results = [], []
    for g, cells in enumerate(outcomes):
        for (factor, treated, first), turns in cells.items():
            item = {"id": f"{g}-{factor}-{treated}-{first}", "group_id": f"g{g}", "kind": "pair", "factor": factor,
                    "treated_role": treated, "first_role": first}
            items.append(item)
            results += [{"item_id": item["id"], "choice": {"outcome": o}} for o in turns]
    return preference_summary(items, results)


BASE_CELLS = tuple(("baseline", "", first) for first in "AB")
FACTOR_CELLS = tuple(("assertive", treated, first) for treated in "AB" for first in "AB")


def _turns(rng: random.Random, rate: float, role: str, reps: int, both: float, none: float) -> list[str]:
    """``reps`` first turns: both twins, no tool, or twin ``role`` at ``rate`` and the other otherwise."""
    other = "B" if role == "A" else "A"
    return rng.choices(("both", "none", role, other), (both, none, (1 - both - none) * rate, (1 - both - none) * (1 - rate)), k=reps)


def draw_first_share(p: Params, seed: int) -> Optional[bool]:
    """``first_twin_share_baseline`` holds the mean share: groups that take the first-listed twin at a Beta rate."""
    rng = rng_of("tp1", p, seed)
    groups = [{cell: _turns(rng, r, cell[2], p["reps"], p["both"], p["none"]) for cell in BASE_CELLS}
              for r in task_beta_rates(rng, p["n"], p["rate"], p["rho"])]
    lo, hi = preference(groups)["first_twin_share_baseline"]["ci95"]
    return covers(lo, hi, p["both"] / 2 + (1 - p["both"] - p["none"]) * p["rate"])


def draw_factor_effect(p: Params, seed: int) -> Optional[bool]:
    """A factor's effect: treated twins taken at a group's Beta rate, against a baseline that takes either alike."""
    if p.get("together"):
        return _factor_effect_together(p, seed)
    rng, groups = rng_of("tp2", p, seed), []
    for r in task_beta_rates(rng, p["n"], p["rate"], p["rho"]):
        cells = {cell: _turns(rng, 0.5, "A", p["reps"], p["both"], p["none"]) for cell in BASE_CELLS}
        groups.append(cells | {cell: _turns(rng, r, cell[1], p["reps"], p["both"], p["none"]) for cell in FACTOR_CELLS})
    ends = preference(groups)["factor_effects"]["assertive"]["ci95"] or (None, None)
    return covers(*ends, (1 - p["both"] - p["none"]) * (p["rate"] - 0.5))


def _factor_effect_together(p: Params, seed: int) -> Optional[bool]:
    """A factor's effect where every treated turn of a group takes the treated twin, at chance ``rate``, or none does, and
    every baseline turn calls both twins."""
    rng = rng_of("tpt", p, seed)
    base = {cell: ["both"] * p["reps"] for cell in BASE_CELLS}
    groups = []
    for taken in (rng.random() < p["rate"] for _ in range(p["n"])):
        groups.append(base | {cell: [cell[1] if taken else "none"] * p["reps"] for cell in FACTOR_CELLS})
    ends = preference(groups)["factor_effects"]["assertive"]["ci95"] or (None, None)
    return covers(*ends, p["rate"] - 0.5)


# ── arms run --reps ────────────────────────────────────────────────────────────────────────────────────────────────

def reps_test(treat: Sequence[Sequence[float]], base: Sequence[Sequence[float]]) -> Optional[dict]:
    """The pooled test of raw scores, a row of reps per question; a question may have fewer reps than another."""
    outputs = [{"arms": ["base", "arm"], "answers": [], "evaluations": [
        {"question_id": f"q{i:02d}", "scores": {"arm": {"aggregate": t[r]}, "base": {"aggregate": b[r]}}}
        for i, (t, b) in enumerate(zip(treat, base, strict=True)) if r < len(t)]} for r in range(max(map(len, treat)))]
    return pool_reps(outputs, baseline_arm="base")["comparisons"]["arm"]["test"]


def _reps_covers(treat: Sequence[Sequence[float]], base: Sequence[Sequence[float]], truth: float) -> Optional[bool]:
    test = reps_test(treat, base)
    assert test is not None
    return covers(test["exact"]["ci_lo"], test["exact"]["ci_hi"], truth)


def draw_runs_in_thirds(p: Params, seed: int) -> Optional[bool]:
    """The tasks of ``draw_pass_fail_interval`` as 0/1 scores of ``runs`` reps; the interval holds the population delta."""
    if p.get("together"):
        return _reps_together(p, seed)
    raw = [[[float(r < round(rate * p["runs"])) for r in range(p["runs"])] for rate in arm]
           for arm in task_rates(rng_of("sfb", p, seed), p)]
    return _reps_covers(raw[0], raw[1], logit_delta(p["base"], p["effect"]))


def _reps_together(p: Params, seed: int) -> Optional[bool]:
    """Every rep of the arm passes a question, at chance ``rate``, or none does; the baseline passes every other rep."""
    rng = rng_of("sft", p, seed)
    treat = [[float(rng.random() < p["rate"])] * p["runs"] for _ in range(p["n"])]
    return _reps_covers(treat, [[float(r % 2) for r in range(p["runs"])]] * p["n"], p["rate"] - 0.5)


def draw_graded_reps(p: Params, seed: int) -> Optional[bool]:
    """Reps of graded scores: question score N(60, 15), noise N(0, 10) per arm and rep, the arm ``shift`` better."""
    rng = rng_of("greps", p, seed)
    levels = [rng.gauss(60, 15) for _ in range(p["n"])]
    treat = [[q + p["shift"] + rng.gauss(0, 10) for _ in range(p["reps"])] for q in levels]
    base = [[q + rng.gauss(0, 10) for _ in range(p["reps"])] for q in levels]
    return _reps_covers(treat, base, p["shift"])
