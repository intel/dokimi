# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Describe agreement and placebo sensitivity across probes of each claim."""

from dokimi.files import InputError

from .measure import BASELINE_ARM, SCORINGS, ProbeRun, outcome


def _placebo_status(run: ProbeRun | None) -> str:
    if run is None or run.errored:
        return "unavailable"
    if run.verdict == "abstained":
        return "abstained"
    return "correct" if run.correct("strict") else "incorrect"


def _substantive_response(run: ProbeRun) -> bool:
    return bool(run.response.strip()) and run.verdict != "abstained"


def _record_substantive_addition(before: ProbeRun, after: ProbeRun, control: ProbeRun | None,
                                 added: bool, counts: dict[str, int]) -> None:
    if control is None or control.errored:
        return
    counts["n_scored_triples"] += 1
    if not (_substantive_response(before) and _substantive_response(control)):
        return
    counts["n_both_controls_answered"] += 1
    if added and not control.correct("strict") and _substantive_response(after):
        counts["n_added"] += 1


def _score_probe(kind: str, question: str, before: ProbeRun | None, after: ProbeRun | None,
                 control: ProbeRun | None, placebo: dict[str, int], substantive: dict[str, int]) -> dict:
    row: dict = {
        "kind": kind, "question": question,
        "placebo": _placebo_status(control),
    }
    if before and after and not before.errored and not after.errored:
        for scoring in SCORINGS:
            row[scoring] = outcome(before.correct(scoring), after.correct(scoring))
        if kind != "reversal":
            added = row["strict"] == "added"
            if added:
                placebo[row["placebo"]] += 1
            _record_substantive_addition(before, after, control, added, substantive)
    return row


def _collect_evidence(runs: list[ProbeRun], with_arm: str):
    grouped: dict[tuple[str, str, str], dict[str, ProbeRun]] = {}
    for run in runs:
        if run.arm in (BASELINE_ARM, with_arm, "placebo"):
            key = (run.atom_id, run.probe_kind, run.question)
            previous = grouped.setdefault(key, {}).setdefault(run.arm, run)
            if previous != run:
                raise InputError(f"conflicting probe runs for atom {run.atom_id!r}, kind {run.probe_kind!r}, "
                                 f"question {run.question!r}, arm {run.arm!r}; expected one observation per arm")

    placebo = dict.fromkeys(("correct", "incorrect", "abstained", "unavailable"), 0)
    substantive = {"n_scored_triples": 0, "n_both_controls_answered": 0, "n_added": 0}
    by_atom: dict[str, list[dict]] = {}
    for (atom_id, kind, question), arms in grouped.items():
        before = arms.get(BASELINE_ARM)
        after = arms.get(with_arm)
        control = arms.get("placebo")
        row = _score_probe(kind, question, before, after, control, placebo, substantive)
        by_atom.setdefault(atom_id, []).append(row)

    return grouped, by_atom, placebo, substantive


def _next_check(probes: list[dict], labels: list[str], regular: list[str], is_mixed: bool) -> str:
    if is_mixed:
        return "review_probes"
    if not regular or len(labels) != len(probes):
        return "repeat_measurement"
    return {
        "degraded": "investigate_conflict",
        "added": "inspect_detail",
        "still_missing": "check_source_and_key",
        "redundant": "test_removal_on_tasks",
    }[regular[0]]


def claim_profiles(runs: list[ProbeRun], *, with_arm: str = "full") -> dict:
    """Keep each paired transition, including reversals, for review of a claim.

    The main 2x2 excludes reversals. Report its placebo breakdown on that same
    population, and show how mixed counts change when reversals are included.
    """
    grouped, by_atom, placebo, substantive = _collect_evidence(runs, with_arm)
    profiles = {}
    multi = mixed = multi_regular = mixed_regular = 0
    for atom_id, probes in by_atom.items():
        labels = [p["strict"] for p in probes if "strict" in p]
        regular = [p["strict"] for p in probes if "strict" in p and p["kind"] != "reversal"]
        is_mixed = len(set(labels)) > 1
        multi += len(labels) >= 2
        mixed += is_mixed
        multi_regular += len(regular) >= 2
        mixed_regular += len(set(regular)) > 1
        profiles[atom_id] = {
            "probes": probes, "n_paired": len(labels), "mixed": is_mixed,
            "next_check": _next_check(probes, labels, regular, is_mixed),
        }
    return {
        "by_atom": profiles,
        "n_multi": multi, "n_mixed": mixed,
        "excluding_reversals": {"n_multi": multi_regular, "n_mixed": mixed_regular},
        "strict_added_by_placebo": placebo,
        **({"strict_placebo_substantive": substantive}
           if any("placebo" in arms for arms in grouped.values()) else {}),
    }
