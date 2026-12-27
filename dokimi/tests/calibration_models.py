# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The data models of tests/calibration_registry.py (#2046): one seeded dataset in, one verdict of the statistic out.

Each ``draw_*`` takes a cell's parameters and a seed, builds one dataset with a known true value, calls the package's
function on it and returns ``True`` when the dataset counts for the entry's claim: the printed interval holds the true
value (a coverage entry), or the statistic calls a difference where there is none (a level entry). ``None`` leaves the
dataset out, where the function returns nothing to read. The models are the pilot's of #2046, run on today's methods.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from typing import Any, Callable, Optional

from dokimi.eval import binary_stats, stats
from dokimi.eval.arms_reps import pool_reps
from dokimi.eval.cross_judge import Measure
from dokimi.eval.interactions import interaction_significance
from dokimi.eval.judge_sequential import sprt, sprt_bounds
from dokimi.harnesses.runner import _correct_across_harnesses
from dokimi.novelty.controls import clustered_ci, control_fields
from dokimi.novelty.retest import retest_summary
from dokimi.novelty.sensitivity import paired_delta
from dokimi.repos import security
from dokimi.repos.compare import sign_flip_summary

Params = Mapping[str, Any]
Draw = Callable[[Params, int], Optional[bool]]


def rng_of(name: str, params: Params, seed: int) -> random.Random:
    """A generator keyed by the model, the cell and the seed, so two cells never share a draw."""
    return random.Random(f"{name}|{sorted(params.items())}|{seed}")


def covers(lo: float | None, hi: float | None, truth: float) -> Optional[bool]:
    """An open end (``None``) holds anything; with both ends open nothing was measured, and the dataset is left out."""
    if lo is None and hi is None:
        return None
    return (lo is None or lo <= truth) and (hi is None or truth <= hi)


def expit(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def logit_mean(fn: Callable[[float], float], base: float, sd: float, steps: int = 4000) -> float:
    """``E[fn(z)]`` for ``z ~ N(logit(base), sd)``, by the midpoint rule over 8 standard deviations each side."""
    centre, width = math.log(base / (1 - base)), 16 * sd / steps
    total = 0.0
    for i in range(steps):
        u = -8 + (i + 0.5) * 16 / steps
        total += fn(centre + u * sd) * math.exp(-u * u / 2) * width / sd
    return total / math.sqrt(2 * math.pi)


def logit_delta(base: float, effect: float, sd: float = 1.5) -> float:
    """The population pass-rate delta of a treatment that adds ``effect`` on a task's logit."""
    return logit_mean(lambda z: expit(z + effect) - expit(z), base, sd)


def logit_interaction(base: float, effect: float, sd: float = 1.5) -> float:
    """The population 2x2 contrast when A and B add ``effect`` on the logit and A+B twice it:
    ``E[p(z+2e) - 2p(z+e) + p(z)]``, 0 with no effect."""
    return logit_mean(lambda z: expit(z + 2 * effect) - 2 * expit(z + effect) + expit(z), base, sd)


# ── scores of a judged question: the pilot's pairs ──────────────────────────────────────────────────────────────────

def score_pairs(rng: random.Random, n: int, shift: float, discrete: bool) -> tuple[list[float], list[float]]:
    """Per-question difficulty N(6, 1.5) shared by both arms, noise N(0, 1) per arm; ``discrete`` rounds to 0..10."""
    treat, control = [], []
    for _ in range(n):
        q = rng.gauss(6.0, 1.5)
        a, b = q + shift + rng.gauss(0, 1), q + rng.gauss(0, 1)
        if discrete:
            a, b = float(min(10, max(0, round(a)))), float(min(10, max(0, round(b))))
        treat.append(a)
        control.append(b)
    return treat, control


def evaluations(arms: Mapping[str, list[float]]) -> list[dict]:
    """``arms.v1`` evaluations: one per question, the arm's score as ``aggregate``."""
    n = len(next(iter(arms.values())))
    return [{"question_id": f"q{i}", "scores": {a: {"aggregate": v[i]} for a, v in arms.items()}} for i in range(n)]


def draw_paired_test_level(p: Params, seed: int) -> bool:
    """No effect: ``paired_test`` calls the arms different (``significant`` True)."""
    t, c = score_pairs(rng_of("sf", p, seed), p["n"], 0.0, p["discrete"])
    return stats.paired_test(t, c, seed=seed)["significant"] is True


def draw_paired_test_interval(p: Params, seed: int) -> Optional[bool]:
    """The interval of ``paired_test`` holds the shift; at shift 0 both arms have one distribution, so 0 is the truth."""
    t, c = score_pairs(rng_of("sfi", p, seed), p["n"], p["shift"], p["discrete"])
    ex = stats.paired_test(t, c, seed=seed)["exact"]
    return covers(ex["ci_lo"], ex["ci_hi"], p["shift"])


def task_rates(rng: random.Random, p: Params) -> tuple[list[float], list[float]]:
    """Per task a pass logit of the base's plus N(0, 1.5); the treatment adds ``effect``; each arm runs ``runs`` times."""
    lb, runs = math.log(p["base"] / (1 - p["base"])), p["runs"]
    treat, control = [], []
    for _ in range(p["n"]):
        z = lb + rng.gauss(0, 1.5)
        control.append(sum(rng.random() < expit(z) for _ in range(runs)) / runs)
        treat.append(sum(rng.random() < expit(z + p["effect"]) for _ in range(runs)) / runs)
    return treat, control


def draw_pass_fail_interval(p: Params, seed: int) -> Optional[bool]:
    """A gate row: the interval of ``paired_test`` over per-task pass rates holds the population delta."""
    t, c = task_rates(rng_of("sfb", p, seed), p)
    ex = stats.paired_test(t, c, seed=seed)["exact"]
    return covers(ex["ci_lo"], ex["ci_hi"], logit_delta(p["base"], p["effect"]))


def draw_gate_runs_interval(p: Params, seed: int) -> Optional[bool]:
    """A ``repo compare`` gate row of ``runs`` cells a task and arm: its unrounded interval holds the population delta."""
    t, c = task_rates(rng_of("sfb", p, seed), p)
    pairs = [{"task": f"t{i}", "baseline": b, "treatment": a, "delta": a - b, "n_baseline": p["runs"],
              "n_treatment": p["runs"]} for i, (a, b) in enumerate(zip(t, c, strict=True))]
    d = sign_flip_summary(pairs, "gate", seed=seed, exact=True)["delta"]
    return covers(d["lo"], d["hi"], logit_delta(p["base"], p["effect"]))


def draw_holm_family(p: Params, seed: int) -> bool:
    """``k`` arms with no effect against one baseline: any arm ``significant_adjusted`` after Holm."""
    rng = rng_of("holm", p, seed)
    qs = [rng.gauss(6.0, 1.5) for _ in range(p["n"])]
    arms = {name: [q + rng.gauss(0, 1) for q in qs] for name in ["baseline", *(f"a{j}" for j in range(p["k"]))]}
    res = stats.arm_significance(evaluations(arms), "baseline", correction="holm", seed=seed)
    return any(r["significant_adjusted"] is True for r in res.values())


INTERACTION_ARMS = ("baseline", "docs", "skill:x", "docs+skill:x")


def _interaction(arms: Mapping[str, list[float]], seed: int) -> dict:
    (result,) = interaction_significance(evaluations(arms), list(INTERACTION_ARMS), "baseline", seed=seed)
    return result


def draw_interaction_level(p: Params, seed: int) -> bool:
    """No interaction (the combined arm adds both effects) on scores: the contrast is called significant."""
    rng = rng_of("ix", p, seed)
    qs = [rng.gauss(6.0, 1.5) for _ in range(p["n"])]
    shifts = dict(zip(INTERACTION_ARMS, (0.0, p["effect"], p["effect"], 2 * p["effect"]), strict=True))
    arms = {a: [q + s + rng.gauss(0, 1) for q in qs] for a, s in shifts.items()}
    return _interaction(arms, seed)["significant"] is True


FOUR_CELL_ARMS = ("baseline", "docs", "mcp", "skill:x", "skill:y", "docs+skill:x", "docs+skill:y", "mcp+skill:x", "mcp+skill:y")


def draw_interaction_family(p: Params, seed: int) -> bool:
    """Four factorial cells, none with an interaction: any contrast ``significant_adjusted`` after the family's Holm."""
    rng = rng_of("ixf", p, seed)
    qs = [rng.gauss(6.0, 1.5) for _ in range(p["n"])]
    e = p["effect"]
    arms = {a: [q + s + rng.gauss(0, 1) for q in qs] for a, s in zip(FOUR_CELL_ARMS, (0.0, *[e] * 4, *[2 * e] * 4), strict=True)}
    res = interaction_significance(evaluations(arms), list(FOUR_CELL_ARMS), "baseline", seed=seed)
    assert len(res) == 4
    return any(r["significant_adjusted"] is True for r in res)


def draw_interaction_pass_fail(p: Params, seed: int) -> Optional[bool]:
    """Pass/fail arms, one run a task: A and B add ``effect`` on the logit, A+B twice it; the interval holds the contrast."""
    rng, lb, e = rng_of("ixb", p, seed), math.log(p["base"] / (1 - p["base"])), p["effect"]
    arms: dict[str, list[float]] = {a: [] for a in INTERACTION_ARMS}
    for _ in range(p["n"]):
        z = lb + rng.gauss(0, 1.5)
        for arm, shift in zip(INTERACTION_ARMS, (0.0, e, e, 2 * e), strict=True):
            arms[arm].append(float(rng.random() < expit(z + shift)))
    truth = logit_interaction(p["base"], e)
    ex = _interaction(arms, seed)["exact"]
    return covers(ex["ci_lo"], ex["ci_hi"], truth)


def draw_arms_reps(p: Params, seed: int) -> bool:
    """``arms run --reps``: reps of one question set with no effect, pooled; the verdict is ``differs``."""
    rng = rng_of("reps", p, seed)
    qs = [rng.gauss(60, 15) for _ in range(p["n"])]
    outs = []
    for _ in range(p["reps"]):
        ev = [{"question_id": f"q{i}", "scores": {"baseline": {"aggregate": q + rng.gauss(0, 10)},
                                                  "docs": {"aggregate": q + rng.gauss(0, 10)}}} for i, q in enumerate(qs)]
        outs.append({"arms": ["baseline", "docs"], "answers": [], "evaluations": ev})
    return pool_reps(outs, baseline_arm="baseline")["comparisons"]["docs"]["verdict"] == "differs"


# ── pass/fail pairs: McNemar ────────────────────────────────────────────────────────────────────────────────────────

def bit_pairs(rng: random.Random, p: Params) -> tuple[list[bool], list[bool], list[int]]:
    """``n`` tasks of ``reps`` runs a task and arm; a task's effect on the logit is ``effect`` plus N(0, ``tau``)."""
    lb, tau = math.log(p["base"] / (1 - p["base"])), p.get("tau", 0.0)
    t, c, units = [], [], []
    for task in range(p["n"]):
        z = lb + rng.gauss(0, 1.5)
        shift = p["effect"] + (rng.gauss(0, tau) if tau else 0.0)
        for _ in range(p.get("reps", 1)):
            c.append(rng.random() < expit(z))
            t.append(rng.random() < expit(z + shift))
            units.append(task)
    return t, c, units


def draw_mcnemar_level(p: Params, seed: int) -> bool:
    """No mean effect: McNemar's exact p calls a difference (``significant`` True)."""
    t, c, units = bit_pairs(rng_of("mc", p, seed), p)
    return binary_stats.mcnemar_test(t, c, units=units)["significant"] is True


def draw_mcnemar_family(p: Params, seed: int) -> bool:
    """``k`` harnesses with no effect against one baseline harness: any ``significant_adjusted`` after the sweep's Holm."""
    rng = rng_of("mcf", p, seed)
    lb = math.log(p["base"] / (1 - p["base"]))
    zs = [lb + rng.gauss(0, 1.5) for _ in range(p["n"])]
    base = [rng.random() < expit(z) for z in zs]
    comparisons = {f"h{j}": {"mcnemar": binary_stats.mcnemar_test([rng.random() < expit(z) for z in zs], base)}
                   for j in range(p["k"])}
    _correct_across_harnesses(comparisons)
    return any(c["mcnemar"]["significant_adjusted"] is True for c in comparisons.values())


def draw_mcnemar_interval(p: Params, seed: int) -> Optional[bool]:
    """Tango's interval of ``mcnemar_test`` holds the population paired delta."""
    t, c, _ = bit_pairs(rng_of("mci", p, seed), p)
    r = binary_stats.mcnemar_test(t, c)
    return covers(r["ci_lo"], r["ci_hi"], logit_delta(p["base"], p["effect"]))


def draw_sign_test(p: Params, seed: int) -> bool:
    """``eval judge agreement``'s comparison of two arms with no effect: the sign test calls it ``significant``."""
    t, c = score_pairs(rng_of("cj", p, seed), p["n"], 0.0, True)
    m = Measure(name="m", kind="aggregate")
    for i, (a, b) in enumerate(zip(t, c, strict=True)):
        m.scores[(str(i), "arm")] = a
        m.scores[(str(i), "base")] = b
    return bool(m.versus("arm", "base")["significant"])


# ── rates: Wilson, the clustered interval, the mean ────────────────────────────────────────────────────────────────

def task_beta_rates(rng: random.Random, k: int, mu: float, rho: float) -> list[float]:
    """``k`` task rates of mean ``mu`` and intraclass correlation ``rho`` (Beta), ``mu`` each at 0, 1 or 0 each at 1."""
    if rho <= 0:
        return [mu] * k
    if rho >= 1:
        return [float(rng.random() < mu) for _ in range(k)]
    s = (1 - rho) / rho
    return [rng.betavariate(mu * s, (1 - mu) * s) for _ in range(k)]


def draw_wilson(p: Params, seed: int) -> bool:
    """``tasks`` tasks of ``reps`` runs pooled into one Wilson interval, which holds the population pass rate ``mu``."""
    rng = rng_of("wc", p, seed)
    rates = task_beta_rates(rng, p["tasks"], p["mu"], p.get("rho", 0.0))
    hits = sum(rng.random() < r for r in rates for _ in range(p.get("reps", 1)))
    lo, hi = binary_stats.wilson_interval(hits, p["tasks"] * p.get("reps", 1))
    return lo <= p["mu"] <= hi


def draw_clustered_ci(p: Params, seed: int) -> Optional[bool]:
    """Novelty's ``ci95``: atoms of ``probes`` wordings that share an atom rate; the interval holds the mean rate."""
    rng = rng_of("cl", p, seed)
    rates = task_beta_rates(rng, p["atoms"], p["mu"], p["rho"])
    per_atom = {f"a{i}": [float(rng.random() < r) for _ in range(p["probes"])] for i, r in enumerate(rates)}
    ci = clustered_ci(per_atom)
    return None if ci is None else ci[0] <= p["mu"] <= ci[1]


def _value(rng: random.Random, shape: str) -> float:
    if shape == "normal":
        return rng.gauss(0.3, 1.0)
    if shape == "beta":  # a share in [0, 1] with mass at both ends, as a checklist coverage or a grounding score
        return rng.betavariate(0.5, 0.5)
    q = rng.betavariate(0.5, 0.5)  # "rubric": a share of 4 rubric points of a per-question rate
    return sum(rng.random() < q for _ in range(4)) / 4


def draw_mean_ci(p: Params, seed: int) -> bool:
    """``mean_ci`` of ``n`` values of a shape (mean 0.3 unbounded, or 0.5 in [0, 1]) holds the mean."""
    rng, shape = rng_of("mean", p, seed), p["shape"]
    vals = [_value(rng, shape) for _ in range(p["n"])]
    ci = stats.mean_ci(vals, bounds=None if shape == "normal" else (0.0, 1.0))
    return ci["lo"] <= (0.3 if shape == "normal" else 0.5) <= ci["hi"]


# ── novelty: sensitivity, the retest floor, the noise controls ─────────────────────────────────────────────────────

def draw_sensitivity(p: Params, seed: int, read: str = "interval") -> Optional[bool]:
    """``skill sensitivity``: a query's rate ``pb`` ~ U(0.3, 0.7), the ablated rate ``pb + delta + U(-0.1, 0.1)``."""
    rng, delta = rng_of("se", p, seed), p["delta"]
    base, arm = [], []
    for i in range(p["queries"]):
        pb = rng.uniform(0.3, 0.7)
        pa = pb + delta + rng.uniform(-0.1, 0.1)
        for _ in range(p["reps"]):
            base.append({"query": f"q{i}", "correct": rng.random() < pb})
            arm.append({"query": f"q{i}", "correct": rng.random() < pa})
    r = paired_delta(base, arm, seed=seed)
    return bool(r["significant"]) if read == "significant" else covers(r["ci_low"], r["ci_high"], delta)


def draw_sensitivity_significant(p: Params, seed: int) -> Optional[bool]:
    """No effect: the sentence is called ``significant``."""
    return draw_sensitivity(p, seed, read="significant")


def draw_retest_floor(p: Params, seed: int) -> bool:
    """Items of one true score, two runs of noise ``sigma``: the first two items are told apart (not below the floor)."""
    rng = rng_of("rt", p, seed)
    pairs = [{"ref": f"i{i}", "first": min(1.0, max(0.0, 0.5 + rng.gauss(0, p["sigma"]))),
              "second": min(1.0, max(0.0, 0.5 + rng.gauss(0, p["sigma"])))} for i in range(p["n"])]
    below = retest_summary(pairs)["below_floor"]
    return not any({b["a"], b["b"]} == {"i0", "i1"} for b in below)


class Run:
    """The fields of a probe run that ``control_fields`` reads."""

    def __init__(self, atom: str, arm: str, ok: bool) -> None:
        self.atom_id, self.arm, self.probe_kind, self.question = atom, arm, "direct", "q"
        self.ok, self.errored = ok, False

    def correct(self, scoring: str) -> bool:
        return self.ok


def novelty_controls(p: Params, seed: int) -> dict:
    """No artifact effect: a probe's pass probability ~ U(0.1, 0.9); baseline, ``full`` and the repeat are three draws."""
    rng = rng_of("dg", p, seed)
    runs = []
    for i in range(p["probes"]):
        q = rng.uniform(0.1, 0.9)
        runs += [Run(f"a{i}", arm, rng.random() < q) for arm in ("no_artifact", "full", "no_artifact_repeat")]
    return control_fields(runs, baseline_arm="no_artifact", with_arm="full", scoring="lenient")


def draw_degraded_within_noise(p: Params, seed: int) -> bool:
    """The degradation is called beyond noise (``degraded_within_noise`` False)."""
    return novelty_controls(p, seed)["degraded_within_noise"] is False


def draw_added_beyond_noise(p: Params, seed: int) -> bool:
    """The gain is called beyond noise (``added_beyond_noise`` True), the reading the docs give the field (#2116)."""
    return novelty_controls(p, seed)["added_beyond_noise"] is True


def draw_sprt(p: Params, seed: int) -> bool:
    """``eval judge validate --sequential``: batches of 10 at accuracy ``p0`` (or ``p1``) up to 120; PASS (or FAIL)."""
    p0, p1 = sprt_bounds(p["gate"])
    acc, wrong = (p0, "PASS") if p["at"] == "p0" else (p1, "FAIL")
    rng, out = rng_of("sprt", p, seed), list[float]()
    while len(out) < 120:
        out += [1.0 if rng.random() < acc else 0.0 for _ in range(10)]
        decision, _ = sprt(out, p["gate"])
        if decision != "continue":
            return decision == wrong
    return False


def draw_security_failed(p: Params, seed: int) -> bool:
    """``repo security --fail-on``: both arms hit every non-critical rule in the same share of cells; the arm fails."""
    rules = [r.id for r in security.RULES.values() if r.severity != "critical"]
    rng = rng_of("sec", p, seed)
    scans = [{"model": "m", "arm": arm, "findings": [{"rule": r} for r in rules if rng.random() < p["rate"]]}
             for arm in ("base", "treat") for _ in range(p["cells"])]
    treat = next(a for a in security.compare_arms(scans, "base")["arms"] if a["arm"] == "treat")
    return bool(treat["failed"])
