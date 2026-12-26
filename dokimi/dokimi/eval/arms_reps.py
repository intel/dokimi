# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pool the repetitions of one ``arms run --reps N`` into paired, per-question deltas with a noise floor.

One run of a question set cannot tell a treatment's effect from the run-to-run noise of
the answering model and the judge: the same 10 questions gave a docs arm -5.6 points
(p 0.025) in one run and -0.5 and -2.0 in the next two. So a verdict is only given over
N >= 2 repetitions, and only where the effect stands above the spread the repetitions show.

The unit of the test is the question, never the question x repetition: each question's
score in an arm is first averaged over the repetitions that scored it, and the paired
sign-flip test (:func:`dokimi.eval.stats.paired_test`) runs over those question means.
Pooling the Q x N cells as independent pairs would count the same question N times and
make noise look significant, the very thing this is here to stop. Where every raw score is 0 or 1 the
question means are pass rates over the reps, and the interval beside that test is Tango's on them
(:func:`dokimi.eval.pass_rate_interval.score_counts`, #2313); p and the verdict stay the test's.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

from dokimi.eval import stats
from dokimi.eval.ask_outcome import ASK
from dokimi.records import records as as_records

#: The verdict of a treatment arm against the baseline over the repetitions.
DIFFERS = "differs"  # significant after correction, the same sign in every rep, and past the noise floor
WITHIN_NOISE = "within_noise"  # a rep disagrees in sign with the others or with the pooled delta, or the delta is no larger than the spread
NOT_SIGNIFICANT = "not_significant"  # the paired test over the question means does not reject
INCONCLUSIVE = "inconclusive"  # too few paired questions, or fewer than two reps that measured the comparison
VERDICTS = (DIFFERS, WITHIN_NOISE, NOT_SIGNIFICANT, INCONCLUSIVE)


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def _mean(values: Sequence[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _round(x: Optional[float], places: int = 2) -> Optional[float]:
    return None if x is None else round(x, places) + 0.0  # + 0.0: no -0.0 in the artifact


def rep_scores(output: Mapping[str, Any]) -> Dict[str, Dict[str, float]]:
    """``{question_id: {arm: aggregate}}`` of one ``arms.v1`` output; an unscored or errored cell is left out.

    An ``expected_outcome: ask`` row is graded on its own rubric (``docs/methodology.md``), so it is not
    pooled with the answer rows; the per-rep files keep it."""
    scores: Dict[str, Dict[str, float]] = {}
    for ev in as_records(output.get("evaluations") or [], source="evaluations", kind="evaluations"):
        if ev.expected_outcome == ASK:
            continue
        for arm in ev.scores:
            value = ev.score(arm)
            if value is not None and math.isfinite(float(value)):
                scores.setdefault(str(ev.question_id), {})[arm] = float(value)
    return scores


def _pass_fail_reps(by_question: Mapping[str, Sequence[tuple]]) -> Optional[int]:
    """The fewest reps behind a question when every raw score of the comparison is 0 or 1, so a mean over reps is a pass
    rate; ``None`` when any is graded (a mean of graded scores can be 0.5 too)."""
    if not all(score in (0, 1) for pairs in by_question.values() for pair in pairs for score in pair):
        return None
    return min(map(len, by_question.values()), default=None)


def _arm_comparison(reps: List[Dict[str, Dict[str, float]]], arm: str, baseline: str) -> Dict[str, Any]:
    """The pooled comparison of *arm* against *baseline* over the repetitions *reps*, test not yet corrected."""
    per_rep: List[Optional[float]] = []
    by_question: Dict[str, List[tuple]] = {}
    for scores in reps:
        deltas = []
        for qid, cells in scores.items():
            if arm in cells and baseline in cells:
                by_question.setdefault(qid, []).append((cells[arm], cells[baseline]))
                deltas.append(cells[arm] - cells[baseline])
        per_rep.append(_mean(deltas))
    questions: List[Dict[str, Any]] = []
    treat: List[float] = []
    ctrl: List[float] = []
    for qid in sorted(by_question):
        pairs = by_question[qid]
        deltas = [a - b for a, b in pairs]
        signs = {_sign(d) for d in deltas}
        questions.append({
            "question_id": qid, "reps": len(pairs), "deltas": [_round(d) for d in deltas],
            "delta_mean": _round(_mean(deltas)),
            # Whether every rep that scored the question moved it the same way (or left it level).
            "agree": None if len(pairs) < 2 else len(signs) == 1,
        })
        treat.append(sum(a for a, _ in pairs) / len(pairs))
        ctrl.append(sum(b for _, b in pairs) / len(pairs))
    judged = [bool(q["agree"]) for q in questions if q["agree"] is not None]
    measured = [d for d in per_rep if d is not None]
    # The noise floor: how far apart the repetitions put this same comparison.
    floor = max(measured) - min(measured) if len(measured) >= 2 else None
    rep_signs = {_sign(d) for d in measured}
    return {
        # Unrounded, for the verdict only: pool_reps removes it. Rounding first can move a delta across the floor.
        "_exact": {"per_rep": per_rep, "floor": floor},
        "per_rep_delta": [_round(d) for d in per_rep],
        "noise_floor": _round(floor),
        "rep_sign_agreement": None if len(measured) < 2 else len(rep_signs) == 1,
        "question_agreement": _round(sum(judged) / len(judged), 4) if judged else None,
        "questions": questions,
        "test": stats.paired_test(treat, ctrl, rounded=False, runs=_pass_fail_reps(by_question)),
    }


def _verdict(cmp: Dict[str, Any], n_reps: int) -> str:
    test = cmp["test"]
    measured = [d for d in cmp["_exact"]["per_rep"] if d is not None]
    if n_reps < 2 or len(measured) < n_reps or test is None or test.get("significant_adjusted") is None:
        return INCONCLUSIVE
    delta = test["exact"]["delta_mean"]
    # The pooled delta runs over question means, which can differ from the rep means when reps score different
    # questions, so it must itself have the sign every rep has.
    if {_sign(d) for d in measured} != {_sign(delta)} or abs(delta) <= cmp["_exact"]["floor"]:
        return WITHIN_NOISE
    return DIFFERS if test["significant_adjusted"] else NOT_SIGNIFICANT


def pool_reps(outputs: Sequence[Mapping[str, Any]], *, baseline_arm: str, correction: str = "holm") -> Dict[str, Any]:
    """The pooled comparison of N ``arms.v1`` outputs of one question set: the body of an ``arms_reps.v1`` file.

    Per arm: its mean score in each rep and over all. Per treatment arm against *baseline_arm*:
    the mean delta of each rep, the noise floor (the spread of those deltas, max - min), whether
    every rep and every question moved the same way, the paired sign-flip test over the
    per-question means (corrected with *correction* across the treatment arms) and a verdict
    from :data:`VERDICTS`. A single rep, or a comparison that any rep left unscored, is pooled too,
    but its verdict is ``inconclusive``. ``ask`` rows are left out (see :func:`rep_scores`).
    """
    reps = [rep_scores(o) for o in outputs]
    arms: List[str] = []
    for o in outputs:
        arms.extend(a for a in (o.get("arms") or []) if a not in arms)
    per_arm = {}
    for arm in arms:
        means = [_mean([cells[arm] for cells in scores.values() if arm in cells]) for scores in reps]
        per_arm[arm] = {"per_rep_mean": [_round(m) for m in means],
                        "mean": _round(_mean([m for m in means if m is not None]))}
    treatments = [a for a in arms if a != baseline_arm]
    comparisons = {arm: _arm_comparison(reps, arm, baseline_arm) for arm in treatments}
    tests = [c["test"] for c in comparisons.values() if c["test"] is not None]
    if tests:
        stats.apply_correction(tests, correction=correction, label="arms_reps")
    for cmp in comparisons.values():
        cmp["verdict"] = _verdict(cmp, len(outputs))
        del cmp["_exact"]
        if cmp["test"] is not None:
            stats.finalize_result(cmp["test"])
    return {
        "reps": len(outputs),
        "baseline_arm": baseline_arm,
        "arms": arms,
        "per_arm": per_arm,
        "comparisons": comparisons,
    }
