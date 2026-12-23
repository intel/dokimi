# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controls that bound the novelty 2x2: placebo gating, a noise floor, atom-clustered CIs.

Each answers a reviewer question the raw ``added`` rate cannot: is the gain just context
(placebo), is it above run-to-run noise (a repeat of the baseline), and how wide is the
interval when the paraphrases of one atom are not independent (an atom-clustered effective size).
"""

from __future__ import annotations

import math

from dokimi.eval.proportion_ci import clopper_pearson, student_t_ppf

# A second no-artifact answer of the same probe, sampled as a new draw. Its flips against
# the baseline are what ``added`` and ``degraded`` would be if the artifact did nothing.
REPEAT_ARM = "no_artifact_repeat"
PLACEBO_ARM = "placebo"
# Level of the sign tests behind ``degraded_within_noise`` (#2044) and ``added_beyond_noise`` (#2116).
DEGRADED_ALPHA = 0.05


def _key(run) -> tuple[str, str, str]:
    return (run.atom_id, run.probe_kind, run.question)


def _usable(runs, arm: str) -> dict:
    return {_key(r): r for r in runs
            if r.arm == arm and r.probe_kind != "reversal" and not r.errored}


def _effective_size(clusters: list[list[float]]) -> float:
    """The atom-clustered effective sample size of the pooled rate: at most the probe count, and the degrees-of-freedom factor can take it below the atom count."""
    k = len(clusters)
    total = sum(len(c) for c in clusters)
    p = sum(sum(c) for c in clusters) / total
    mbar = total / k
    var = sum((sum(c) - p * len(c)) ** 2 for c in clusters) / (k * (k - 1) * mbar ** 2)
    # Kish's size of the atoms as weights: the atom count for equal probe counts, less for unequal ones.
    floor = total ** 2 / sum(len(c) ** 2 for c in clusters)
    n_eff = min(total, max(floor, p * (1 - p) / var)) if var > 0 and 0 < p < 1 else floor
    # Korn-Graubard's degrees-of-freedom adjustment: 1 with one probe per atom, 1 without SciPy.
    t_probes, t_atoms = student_t_ppf(0.975, total - 1), student_t_ppf(0.975, k - 1)
    if t_probes is not None and t_atoms is not None:  # mutation-ok[drop-clause]: one SciPy, both or neither
        n_eff = max(1.0, n_eff * (t_probes / t_atoms) ** 2)
    return n_eff


def clustered_ci(per_atom: dict[str, list[float]]) -> list[float] | None:
    """Korn-Graubard 95% interval of a probe rate at the atom-clustered effective sample size.

    The paraphrases of one atom succeed or fail together, so counting three correlated wordings
    as three trials comes out too narrow. Before the degrees-of-freedom factor the effective size
    lies between the atom count, as if an atom's paraphrases were one probe, and the probe count,
    as if they were independent (with unequal probe counts per atom the lower end is Kish's size
    of the atoms as weights, below the atom count). The factor is below 1 whenever atoms have
    more probes than there are atoms, so it takes the size lower still (5 atoms of 3 probes, every
    probe a miss: 2.98, about 0.6 times the atom count, and the interval ``[0.0, 0.7096]`` is wider
    than the ``[0.0, 0.5218]`` of 5 atoms of one miss). With one probe per atom this is exactly the
    Clopper-Pearson interval over the atoms, which covers at least 95% at 5 to 30 atoms where a
    percentile bootstrap covered as little as 22.5% (#1589). With several probes per atom the
    coverage is simulated, not guaranteed: 94.2% at the lowest of 72 scenarios, and about 93% for
    30 atoms of 3 probes at rate 0.1 with half the atoms all-or-nothing.
    Without SciPy it is Wilson's interval at the effective size, with no degrees-of-freedom factor.
    """
    clusters = [values for values in per_atom.values() if values]
    if len(clusters) < 5:
        return None
    total = sum(len(c) for c in clusters)
    n_eff = _effective_size(clusters)
    lo, hi = clopper_pearson(sum(sum(c) for c in clusters) / total * n_eff, n_eff)
    return [round(lo, 4), round(hi, 4)]


def placebo_gated(runs, *, baseline_arm: str, with_arm: str, scoring: str) -> dict | None:
    """``added`` that also beats the placebo: right with the artifact, wrong without it,
    and wrong with domain-mismatched text of the same length.

    ``None`` when no placebo arm ran. Only probes answered in all three arms count.
    """
    placebo = _usable(runs, PLACEBO_ARM)
    if not placebo or with_arm == PLACEBO_ARM:
        return None
    baseline, with_runs = _usable(runs, baseline_arm), _usable(runs, with_arm)
    per_atom: dict[str, list[float]] = {}
    for key, run in with_runs.items():
        before, ctrl = baseline.get(key), placebo.get(key)
        if before is None or ctrl is None:
            continue
        gated = run.correct(scoring) and not before.correct(scoring) and not ctrl.correct(scoring)
        per_atom.setdefault(run.atom_id, []).append(1.0 if gated else 0.0)
    n = sum(len(v) for v in per_atom.values())
    count = int(sum(sum(v) for v in per_atom.values()))
    if not n:  # no probe answered in all three arms: nothing was measured, not a rate of 0
        return {"n_paired": 0, "count": 0, "rate": None, "ci95": None}
    return {
        "n_paired": n,
        "count": count,
        "rate": round(count / n, 4),
        "ci95": clustered_ci(per_atom),
    }


def noise_floor(runs, *, baseline_arm: str, scoring: str) -> dict | None:
    """Flip rates between two no-artifact answers of the same probe.

    ``added`` here is wrong-then-right and ``degraded`` right-then-wrong with no artifact
    at all; a with-artifact rate inside this floor is not evidence. ``None`` without the
    repeat arm.
    """
    repeat = _usable(runs, REPEAT_ARM)
    if not repeat:
        return None
    baseline = _usable(runs, baseline_arm)
    added = degraded = n = 0
    flips: dict[str, list[float]] = {}
    for key, run in repeat.items():
        before = baseline.get(key)
        if before is None:
            continue
        n += 1
        first, second = before.correct(scoring), run.correct(scoring)
        added += second and not first
        degraded += first and not second
        flips.setdefault(run.atom_id, []).append(1.0 if second and not first else 0.0)
    if not n:
        return None
    return {
        "n_paired": n,
        "draws": 1,
        "added": round(added / n, 4),
        "degraded": round(degraded / n, 4),
        "ci95_added": clustered_ci(flips),
    }


def _common_flips(runs, *, baseline_arm: str, with_arm: str, scoring: str) -> dict | None:
    """The with-arm and repeat flips against the baseline, over the probes that all three
    arms answered. The derived controls read these, so a difference between the with-arm
    rate and the floor is never a difference between two probe populations."""
    baseline, with_runs = _usable(runs, baseline_arm), _usable(runs, with_arm)
    repeat = _usable(runs, REPEAT_ARM)
    keys = [k for k in with_runs if k in baseline and k in repeat]
    if not keys:
        return None
    # mutation-ok[bump-int]: only added - floor_added is read, so a common start cancels
    added = floor_added = 0
    net: dict[str, int] = {}
    gained: dict[str, int] = {}
    for key in keys:
        before = baseline[key].correct(scoring)
        after = with_runs[key].correct(scoring)
        again = repeat[key].correct(scoring)
        added += after and not before
        floor_added += again and not before
        net[key[0]] = net.get(key[0], 0) + (before and not after and again) - (before and after and not again)
        gained[key[0]] = gained.get(key[0], 0) + (not before and after and not again) - (not before and again and not after)
    n = len(keys)
    return {"added": added / n, "floor_added": floor_added / n,
            "degraded_only_with": sum(v > 0 for v in net.values()),
            "degraded_only_repeat": sum(v < 0 for v in net.values()),
            "added_only_with": sum(v > 0 for v in gained.values()),
            "added_only_repeat": sum(v < 0 for v in gained.values())}


def _beyond_noise(only_with: int, only_repeat: int) -> bool | None:
    """Whether the atoms whose probes flip more with the artifact than in the repeat draw outnumber
    those where the repeat flips more, by an exact one-sided sign test below :data:`DEGRADED_ALPHA`;
    ``None`` when so few atoms have a sign that even all of them on the artifact's side could not
    reach that level (fewer than 5). An atom's wordings fail together, so the atom, not the probe,
    is one sign; with no artifact effect the two counts are exchangeable, so the one-sided tail is
    the share of ``Binomial(n, 1/2)`` at or below ``only_repeat``."""
    n = only_with + only_repeat
    # mutation-ok[shift-boundary]: 0.5 ** n is 1/2**n, never exactly 0.05
    if 0.5 ** n >= DEGRADED_ALPHA:
        return None
    tail = sum(math.comb(n, i) for i in range(only_repeat + 1)) / 2 ** n
    # mutation-ok[shift-boundary]: tail is k / 2**n, never exactly 0.05
    return tail < DEGRADED_ALPHA


def _degraded_within_noise(only_with: int, only_repeat: int) -> bool | None:
    """``False`` only when :func:`_beyond_noise` finds the degradation beyond the repeat draw's (#2044)."""
    beyond = _beyond_noise(only_with, only_repeat)
    return None if beyond is None else not beyond


def control_fields(runs, *, baseline_arm: str, with_arm: str, scoring: str) -> dict:
    """The control keys :func:`~dokimi.novelty.measure.paired_outcomes` adds when the
    placebo or the repeat arm ran; empty otherwise, so old outputs are unchanged.

    ``added_net_of_noise``, ``added_beyond_noise`` and ``degraded_within_noise`` are omitted when no
    probe was answered in all three arms: a pass for a degradation nobody measured is worse than none.
    ``added_beyond_noise`` is ``True`` when more atoms gain with the artifact and not in the repeat
    draw than the reverse, by :func:`_beyond_noise` (#2116); it and ``degraded_within_noise`` are
    ``None`` when fewer than 5 atoms have a sign.
    """
    fields: dict = {}
    gated = placebo_gated(runs, baseline_arm=baseline_arm, with_arm=with_arm, scoring=scoring)
    if gated is not None:
        fields["added_over_placebo"] = gated
    floor = noise_floor(runs, baseline_arm=baseline_arm, scoring=scoring)
    if floor is not None:
        fields["noise_floor"] = floor
        common = _common_flips(runs, baseline_arm=baseline_arm, with_arm=with_arm,
                               scoring=scoring)
        if common is not None:
            fields["added_net_of_noise"] = round(common["added"] - common["floor_added"], 4)
            fields["added_beyond_noise"] = _beyond_noise(common["added_only_with"], common["added_only_repeat"])
            fields["degraded_within_noise"] = _degraded_within_noise(
                common["degraded_only_with"], common["degraded_only_repeat"])
    return fields


def _resisted(runs, arm: str) -> dict:
    return {_key(r): r.verdict != "wrong_reversed" for r in runs
            if r.arm == arm and r.probe_kind == "reversal" and not r.errored}


def reversal_by_arm(runs, arms) -> dict[str, float | None]:
    """Share of planted-inversion probes each arm refused; ``None`` for an arm with none."""
    out: dict[str, float | None] = {}
    for arm in arms:
        resisted = _resisted(runs, arm)
        out[arm] = round(sum(resisted.values()) / len(resisted), 4) if resisted else None
    return out


def reversal_paired(runs, *, baseline_arm: str, with_arm: str) -> dict | None:
    """Reversal resistance paired by probe: resisted only with the artifact, only without it.

    ``difference`` is with minus without over the pairs; ``None`` when no probe has both.
    """
    before, after = _resisted(runs, baseline_arm), _resisted(runs, with_arm)
    keys = sorted(before.keys() & after.keys())
    if not keys:
        return None
    only_with = sum(1 for k in keys if after[k] and not before[k])
    only_without = sum(1 for k in keys if before[k] and not after[k])
    both = sum(1 for k in keys if before[k] and after[k])
    return {
        "n_paired": len(keys),
        "resisted_only_with": only_with,
        "resisted_only_without": only_without,
        "resisted_both": both,
        "resisted_neither": len(keys) - only_with - only_without - both,
        "difference": round((only_with - only_without) / len(keys), 4),
    }
