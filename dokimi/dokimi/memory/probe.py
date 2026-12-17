# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Score matched observations of recall, task outcomes and token use after Dream."""

from __future__ import annotations

from collections import Counter
from typing import Literal, TypedDict

from dokimi.artifacts import load_artifact
from dokimi.files import InputError

ARMS = ("before", "after_full", "after_brief")


class Cell(TypedDict):
    recalled: bool
    task_passed: bool
    input_tokens: int
    output_tokens: int


class Totals(TypedDict):
    trials: int
    recalled: int
    task_passed: int
    input_tokens: int
    output_tokens: int


class Trial(TypedDict):
    case: str
    repeat: int
    arms: dict[str, Cell]
    recall_lost: list[str]
    task_regressions: list[str]


class ProbeReport(TypedDict):
    model: str
    case_count: int
    trial_count: int
    arms: dict[str, Totals]
    trials: list[Trial]


def report(path: str) -> ProbeReport:
    return score(load_artifact("memory_probe", path), path)


def score(doc: dict, path: str) -> ProbeReport:
    results: list[Trial] = []
    totals: dict[str, Counter[str]] = {arm: Counter() for arm in ARMS}
    expected: dict[str, str] = {}
    seen: set[tuple[str, int]] = set()
    for trial in sorted(doc["trials"], key=lambda row: (row["case"], row["repeat"])):
        case, repetition = trial["case"], int(trial["repeat"])
        key = case, repetition
        if key in seen:
            raise InputError(f"{path}: duplicate trial {case} repeat {repetition}")
        seen.add(key)
        fact = trial["expected_fact"]
        if expected.setdefault(case, fact) != fact:
            raise InputError(f"{path}: {case} has different expected facts across repeats")
        cells = {arm: _score(trial[arm], fact) for arm in ARMS}
        for arm, result in cells.items():
            totals[arm]["recalled"] += int(result["recalled"])
            totals[arm]["task_passed"] += int(result["task_passed"])
            totals[arm]["input_tokens"] += result["input_tokens"]
            totals[arm]["output_tokens"] += result["output_tokens"]
        results.append({"case": case, "repeat": repetition, "arms": cells,
                        "recall_lost": _regressions(cells, "recalled"),
                        "task_regressions": _regressions(cells, "task_passed")})
    return {
        "model": doc["model"],
        "case_count": len(expected),
        "trial_count": len(results),
        "arms": {arm: _totals(totals[arm], len(results)) for arm in ARMS},
        "trials": results,
    }


def _score(cell: dict, fact: str) -> Cell:
    return {
        "recalled": cell["fact"] == fact,
        "task_passed": cell["task_passed"],
        "input_tokens": int(cell["input_tokens"]),
        "output_tokens": int(cell["output_tokens"]),
    }


def _totals(counts: Counter[str], trials: int) -> Totals:
    return {"trials": trials, "recalled": counts["recalled"], "task_passed": counts["task_passed"],
            "input_tokens": counts["input_tokens"], "output_tokens": counts["output_tokens"]}


def _regressions(cells: dict[str, Cell], measure: Literal["recalled", "task_passed"]) -> list[str]:
    if not cells["before"][measure]:
        return []
    return [arm for arm in ARMS[1:] if not cells[arm][measure]]
