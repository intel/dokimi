# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Screen measured variants against two unchanged baseline runs."""

from __future__ import annotations

from .compare import _improves, _observed_regression, _rank, _split, compare
from .contracts import graded


def _evidence(first: dict, second: dict) -> dict:
    losses = set(first["losses"])
    other = set(second["losses"])
    return {
        "stable_gains": sorted(set(first["gains"]) & set(second["gains"])),
        "stable_losses": sorted(losses & other),
        "uncertain_losses": sorted(losses ^ other),
    }


def _screen(first: dict, second: dict, resource: str) -> dict:
    evidence = _evidence(first, second)
    reports = [first, second]
    if any(r["new_overcalls"] or r.get("violations") for r in reports) or evidence["stable_losses"]:
        status = "regression"
    elif any(r["ungraded"] or r["unpaired"] or not r["pairs"] for r in reports):
        status = "inconclusive"
    elif not all(_improves(r, resource) for r in reports):
        status = "inconclusive"
    elif evidence["uncertain_losses"]:
        net_gain = all(len(r["gains"]) > len(r["losses"]) for r in reports)
        status = "repeat_required" if evidence["stable_gains"] and net_gain else "inconclusive"
    else:
        status = "no_observed_regression"
    return {**evidence, "status": status}


def _candidate(base: dict, repeat: dict, edit: dict, resource: str) -> dict:
    first, second = compare(base, edit), compare(repeat, edit)
    return {"original": first, "against_repeat": second, **_screen(first, second, resource)}


def _order(trial: dict, resource: str) -> tuple:
    return (trial["status"] == "repeat_required", *_rank(trial["original"], resource))


def screen(base: dict, repeat: dict, candidates: list[dict], resource: str) -> dict:
    """Read holdout grades only after deciding which training variant to inspect."""
    left, right = _split(base, "train"), _split(repeat, "train")
    noise = compare(left, right)
    trials = [_candidate(left, right, _split(c, "train"), resource) for c in candidates]
    eligible = [i for i, t in enumerate(trials) if t["status"] in ("repeat_required", "no_observed_regression")]
    result = {"training": trials, "unchanged_repeat": noise, "selected": None, "holdout": None,
              "tie_breaker": resource, "status": "inconclusive"}
    if not eligible:
        return result
    winner = min(eligible, key=lambda i: _order(trials[i], resource))
    chosen = candidates[winner]
    hold = _candidate(_split(base, "holdout"), _split(repeat, "holdout"), _split(chosen, "holdout"), resource)
    status = hold["status"]
    if any(_observed_regression(hold[k]) for k in ("original", "against_repeat")):
        status = "regression"
    elif trials[winner]["status"] == "repeat_required":
        status = "inconclusive"
    return {**result, "selected": chosen["variant"], "holdout": hold, "status": status}


def placements(studies: list[dict]) -> list[dict]:
    """Keep intervention and exposure separate from the all-assigned outcome."""
    rows = []
    for study in studies:
        training = [graded(r) for r in study["rows"] if r["split"] == "train"]
        rows.append({"variant": study["variant"], "intervention": study.get("intervention"),
                     "assigned": len(training), "passed": sum(r["passed"] is True for r in training),
                     "exposed": sum(r.get("exposed") is True for r in training),
                     "unknown_exposure": sum(r.get("exposed") is None for r in training)})
    return rows


def optimize_studies(base: dict, candidates: list[dict], resource: str, repeat: dict | None) -> dict:
    from dokimi.files import InputError

    from .compare import optimize
    from .contracts import validate_rows

    if repeat is None:
        result = optimize(base, candidates, resource)
    else:
        validate_rows(base["rows"] + repeat["rows"])
        for edit in candidates:
            validate_rows(base["rows"] + edit["rows"] + repeat["rows"])
        if len({c["variant"] for c in candidates}) != len(candidates):
            raise InputError("duplicate candidate name")
        if not all(_split(base, s)["rows"] for s in ("train", "holdout")):
            raise InputError("optimization requires train and holdout tasks")
        result = screen(base, repeat, candidates, resource)
    return {**result, "placements": placements([base, *candidates])}
