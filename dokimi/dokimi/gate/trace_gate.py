# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A paired gate on the trace graph: does a candidate take fewer steps and keep the ones a task needs?

Input is one row per run: ``{"task", "arm", "reward", "path"}``, where ``path`` is the run's trace path
(:func:`dokimi.repos.trace_path.trace_path`). Pure data, no I/O, so the gate stays below the tracks that read traces.

Required steps come from the baseline, per task:

* a step is required when every passing baseline run (reward at least ``pass_at``) has it, and its absence
  is fatal: among the runs of that task that lack it, at most half pass. The control arm's runs and the
  candidate's own runs are not counted. Other candidate arms in the manifest are, so the verdict for one
  candidate can depend on which other arms are present.
  A step a task can do without is never required, so the gate does not pin a path the task does not need.
  A policy step (``always``, e.g. ``test``) is required whenever the passing baseline runs all have it, even
  where the reward does not show it: a run that skips testing and still passes is not a shorter path that
  keeps what the task needs.
* a pair ``(a, b)`` of required steps is an order that must hold when every passing baseline run has ``a``
  before ``b`` (first occurrences). An order the baseline disagrees on, such as a retry cycle, is not required.

Per task, the candidate and the baseline are compared on:

* reward (mean over runs), which must not drop by more than ``margin``;
* the share of runs that keep every required step, and the share that keep every required order, each of
  which must not drop by more than ``must_margin``;
* excess: the labels of a path that are not required steps. It must fall, with its bootstrap interval below 0.

Task means are the paired units; the bootstrap resamples tasks (seed 0, ``n_resamples`` draws).
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Any, Iterable

DEFAULT_OPTIONAL = frozenset({"load_skill", "read", "search", "read_input", "explore_skill", "read_skill_file"})
CONTROL_ARM = "none"


@dataclass
class Requirements:
    steps: dict[str, frozenset[str]] = field(default_factory=dict)  # task -> required labels
    orders: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # task -> required (a, b) pairs

    def steps_of(self, task: str) -> frozenset[str]:
        return self.steps.get(task, frozenset())

    def orders_of(self, task: str) -> list[tuple[str, str]]:
        return self.orders.get(task, [])


def _index(path: list[str], label: str) -> int | None:
    return path.index(label) if label in path else None


def required(trials: Iterable[dict[str, Any]], baseline: str, *, control: str = CONTROL_ARM,
             pass_at: float = 1.0, optional: frozenset[str] = DEFAULT_OPTIONAL,
             always: frozenset[str] = frozenset()) -> Requirements:
    rows = list(trials)
    req = Requirements()
    for task in sorted({t["task"] for t in rows}):
        of_task = [t for t in rows if t["task"] == task]
        baseline_runs = [t for t in of_task if t["arm"] == baseline]
        if not baseline_runs:  # the baseline was never run on this task: there is no pair to compare
            continue
        passing = [t["path"] for t in baseline_runs if float(t["reward"]) >= pass_at]
        if not passing:  # every baseline run fails: nothing to require, and the policy steps would be dropped silently
            raise ValueError(f"task {task!r}: no run of baseline {baseline!r} reaches reward {pass_at:g}; "
                             "it is not evidence for a comparison")
        common = set(passing[0]).intersection(*map(set, passing[1:]))
        steps = common.intersection(always)
        for step in common - optional - steps:
            lacking = [t for t in of_task if t["arm"] != control and step not in t["path"]]
            if lacking and sum(float(t["reward"]) >= pass_at for t in lacking) / len(lacking) <= 0.5:
                steps.add(step)
        req.steps[task] = frozenset(steps)
        orders = []
        for a in sorted(steps):
            for b in sorted(steps):
                if a != b and all(p.index(a) < p.index(b) for p in passing if a in p and b in p):
                    orders.append((a, b))
        req.orders[task] = orders
    return req


def keeps(path: list[str], task: str, req: Requirements) -> tuple[bool, bool]:
    """Whether a path keeps every required step, and every required order between steps it has."""
    steps_ok = req.steps_of(task).issubset(path)
    order_ok = True
    for a, b in req.orders_of(task):
        ia, ib = _index(path, a), _index(path, b)
        if ia is not None and ib is not None and ia > ib:
            order_ok = False
    return steps_ok, order_ok


def excess(path: list[str], task: str, req: Requirements) -> int:
    needed = req.steps_of(task)
    return sum(1 for label in path if label not in needed)


def bootstrap_ci(values: list[float], *, n_resamples: int = 10_000, seed: int = 0,
                 confidence: float = 0.95) -> tuple[float, float, float]:
    """(mean, lo, hi): a seeded percentile bootstrap of the mean over ``values``."""
    if not values:
        return (float("nan"), float("nan"), float("nan"))
    mean = statistics.fmean(values)
    if len(values) == 1:
        return (mean, mean, mean)
    rng = random.Random(seed)
    n = len(values)
    draws = sorted(statistics.fmean(values[rng.randrange(n)] for _ in range(n)) for _ in range(n_resamples))
    alpha = (1 - confidence) / 2
    lo = draws[int(alpha * n_resamples)]
    hi = draws[min(n_resamples - 1, int((1 - alpha) * n_resamples))]
    return (mean, lo, hi)


def _task_summary(runs: list[dict[str, Any]], task: str, req: Requirements) -> dict[str, float]:
    kept = [keeps(r["path"], task, req) for r in runs]
    return {
        "reward": statistics.fmean(float(r["reward"]) for r in runs),
        "steps_kept": sum(k[0] for k in kept) / len(kept),
        "order_kept": sum(k[1] for k in kept) / len(kept),
        "excess": statistics.fmean(excess(r["path"], task, req) for r in runs),
        "hops": statistics.fmean(len(r["path"]) for r in runs),
    }


def gate(trials: Iterable[dict[str, Any]], baseline: str, candidate: str, *, margin: float = 0.10,
         must_margin: float = 0.05, n_resamples: int = 10_000, seed: int = 0, pass_at: float = 1.0,
         optional: frozenset[str] = DEFAULT_OPTIONAL, control: str = CONTROL_ARM,
         always: frozenset[str] = frozenset()) -> dict[str, Any]:
    rows = list(trials)
    # only tasks the candidate ran are judged: a task it never ran is skipped below, so a baseline that fails
    # every run there must not refuse the whole gate
    candidate_tasks = {t["task"] for t in rows if t["arm"] == candidate}
    # the candidate's own runs never count as evidence that a step is not fatal: they would excuse the step they skip
    req = required([t for t in rows if t["arm"] != candidate and t["task"] in candidate_tasks], baseline,
                   control=control, pass_at=pass_at, optional=optional, always=always)
    tasks = sorted({t["task"] for t in rows
                    if t["arm"] == baseline} & {t["task"] for t in rows if t["arm"] == candidate})
    if not tasks:
        raise ValueError(f"no task has both {baseline!r} and {candidate!r} runs")
    if len(tasks) < 2:
        # one task gives a degenerate bootstrap: the CI collapses to the point estimate and would accept on it
        raise ValueError(f"{candidate!r} and {baseline!r} share only {len(tasks)} task; the gate needs at least 2")
    diffs: dict[str, list[float]] = {k: [] for k in ("reward", "steps_kept", "order_kept", "excess", "hops")}
    per_task: dict[str, Any] = {}
    for task in tasks:
        base = _task_summary([t for t in rows if t["task"] == task and t["arm"] == baseline], task, req)
        cand = _task_summary([t for t in rows if t["task"] == task and t["arm"] == candidate], task, req)
        per_task[task] = {"baseline": base, "candidate": cand, "required": sorted(req.steps_of(task))}
        for key in diffs:
            diffs[key].append(cand[key] - base[key])
    stats = {key: bootstrap_ci(vals, n_resamples=n_resamples, seed=seed) for key, vals in diffs.items()}
    checks = {
        "reward": _floor_check(stats["reward"], -margin),
        "required_steps": _floor_check(stats["steps_kept"], -must_margin),
        "required_order": _floor_check(stats["order_kept"], -must_margin),
        "excess_shorter": {"ok": stats["excess"][0] < 0 and stats["excess"][2] < 0,
                           "delta": stats["excess"][0], "ci": [stats["excess"][1], stats["excess"][2]]},
    }
    missing_policy_tasks = _policy_gaps(always, tasks, req)
    return {
        "baseline": baseline,
        "candidate": candidate,
        "tasks": len(tasks),
        "unapplied_policy_steps": [step for step, missing in missing_policy_tasks.items() if len(missing) == len(tasks)],
        "policy_step_missing_tasks": missing_policy_tasks,
        "accept": all(c["ok"] for c in checks.values()),
        "checks": checks,
        "deltas": {k: {"mean": v[0], "ci": [v[1], v[2]]} for k, v in stats.items()},
        "per_task": per_task,
    }


def _policy_gaps(always: frozenset[str], tasks: list[str], req: Requirements) -> dict[str, list[str]]:
    return {step: missing for step in sorted(always) if (missing := [task for task in tasks if step not in req.steps_of(task)])}


def _floor_check(stat: tuple[float, float, float], floor: float) -> dict[str, Any]:
    mean, lo, hi = stat
    # Subtracting task proportions can put an equal bound a few float steps below the floor.
    at_floor = math.isclose(lo, floor, rel_tol=1e-15)
    return {"ok": lo >= floor or at_floor, "delta": mean, "ci": [lo, hi], "floor": floor}
