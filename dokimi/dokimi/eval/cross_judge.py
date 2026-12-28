# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Is an arm's verdict a property of the arm, or of the judge that scored it?

An arms report states one delta from one judge. On the perf golden set that
delta changed sign with the judge: the stored run said the skill arm beat
baseline on 54 questions and lost 15 (p<0.001); Haiku 4.5, scoring the same
answers with the same prompt, said it lost 50-29 (p=0.024); gpt-oss-120b said
44-32 (p=0.21). Answer length does not explain the gap (|r| <= 0.18 for every
judge). Per question, two different judges agree on the direction 49-73% of
the time — about as often as one judge agrees with its own re-draw (68-76%) —
so per-question verdicts are noise and only the per-arm count means anything.
Nothing in the report shows that; a judge panel averages the disagreement away.

This scores the same arms with several judges (and, optionally, takes
required-point coverage from :mod:`dokimi.eval.checklist` as further
measures) and labels each arm by whether the *significant* measures agree.
"Significant" is after a Holm correction over the measures that vote on that
arm: with six to eight measures at α=0.05, one raw p < 0.05 is far more likely
than 5% on an arm with no effect.

* ``CONSISTENT +`` / ``CONSISTENT −`` — at least one measure significant, none
  significant the other way, every point estimate on the same side.
* ``LEANING +`` / ``LEANING −`` — significant one way, none significant the
  other way, but some point estimates disagree.
* ``JUDGE-DEPENDENT`` — significant in both directions. Do not ship on it.
* ``NO DETECTABLE EFFECT`` — no measure significant.
* ``NOT MEASURED`` — no measure that votes scored a single question of the arm
  against baseline (every call errored, or every judge is gated out). It is not
  "no effect": nothing was compared.

A label whose significant measures all rest on one judge says so —
``CONSISTENT + (one judge)`` — because then it is one judge's verdict, not
agreement across judges. ``pairwise X → Y`` reuses X's decided verdicts, so it
counts as X's for this check, and X's absolute and grounded measures are X's
too.

A judge's verdict should only count if the judge can order answers whose order
is known. Pass ``eval judge validate`` reports with :meth:`CrossJudgeReport.
apply_validity` and every measure from a judge that FAILED its gate — its
grounded scoring included — is shown but left out of the label. With
``require_validated`` only judges that PASSED vote. On the Opus-answer perf run
that is the difference between JUDGE-DEPENDENT (an unvalidated stored judge
+3.2, 60/15, against a gate-passing pairwise judge, 27/49) and CONSISTENT −
(one judge). Neither is evidence the gate-passing judge is right on arm
comparisons; it is evidence the other one was never checked.
"""

from __future__ import annotations

import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from dokimi.question_ids import refuse_repeats
from dokimi.eval.binary_stats import exact_binomial_two_sided
from dokimi.eval.comparison_verdict import ComparisonVerdict, decide
from dokimi.eval.judge_context import (
    JUDGE_CONTEXT_BASELINE, PROTOCOL_WITHHELD, SOURCE_STORED, SOURCE_WITHHELD, JudgeContextStore,
)
from dokimi.eval.question_text import require_question_text
from dokimi.records import ASK, Answer, Record, RecordError, RecordLike, Run, arm_answers, arm_scores
from dokimi.records import record as as_record
from dokimi.records import records as as_records
from dokimi.eval.stats import adjust_pvalues, mean_ci
from dokimi.eval.unit_interval import share_delta_ci
from dokimi.files import InputError
from dokimi.digest import digest_text

logger = logging.getLogger(__name__)

ALPHA = 0.05

#: The arrow of a verdict that reads as a direction: ``+`` for an improvement, ``−`` for a regression.
_DIRECTION = {ComparisonVerdict.IMPROVED: 1, ComparisonVerdict.REGRESSED: -1}


def _sign(mean: Optional[float]) -> int:
    """+1 or -1 for the direction of a mean delta; 0 for none (missing, a tie, or NaN).

    Read through the seam with the test passed, so only the sign of the mean decides.
    """
    return _DIRECTION.get(decide(mean, significant=True), 0)


def _nan_mean(row: Dict[str, Any]) -> bool:
    """True when the row's mean delta is NaN: such a measure has no direction and corroborates no judge."""
    mean = (row.get("delta") or {}).get("mean")
    return isinstance(mean, float) and math.isnan(mean)


#: Scores (library, question, answer, ground_truth, context) -> aggregate.
Scorer = Callable[[str, str, str, Optional[str], str], float]


@dataclass
class Measure:
    """One judge or axis: per (question_id, arm) score."""

    name: str
    kind: str  # "aggregate" | "grounded" | "pairwise" | "coverage"
    scores: Dict[Tuple[Union[str, int], str], Optional[float]] = field(default_factory=dict)
    #: "PASS" / "FAIL" from this judge's own judge-validity run; None = not validated.
    gate: Optional[str] = None
    #: "stored" when every score saw the stored material, "none" when none did,
    #: "mixed" when a stored measure's scores differ (no PASS validates it).
    context: str = "none"
    #: Answers sent to the judge, how many it returned no score for, and why the
    #: first of those failed. Zero for a measure read from a file.
    asked: int = 0
    unscored: int = 0
    first_error: Optional[str] = None

    def record(self, key: Tuple[Union[str, int], str], value: Optional[float], error: Optional[str]) -> None:
        """Keep one judged answer's score; an *error* instead counts it as unscored."""
        self.scores[key] = value
        if error is not None:
            self.unscored += 1
            self.first_error = self.first_error or error

    def unscored_note(self, name: Optional[str] = None) -> str:
        """``<name> (<kind>): N of M answers unscored, first error: ...``; *name* defaults to the measure's."""
        return (f"{name or self.name} ({self.kind}): {self.unscored} of {self.asked} answers unscored, "
                f"first error: {self.first_error}")

    def _interval(self, pairs: Sequence[Tuple[float, float]]) -> Dict[str, Any]:
        """The mean of ``score - baseline`` with its 95% interval, by what the scores are.

        Pairwise verdicts (one of -1, 0, 1 against a baseline of 0) are pairs won and lost, and coverages are shares: both
        take :func:`~dokimi.eval.unit_interval.share_delta_ci`, open when no question changed. A 0-100 score, or a
        file's value outside those ranges, takes :func:`~dokimi.eval.stats.mean_ci`.
        """
        deltas = [v - b for v, b in pairs]
        if self.kind == "pairwise" and all(d in (-1, 0, 1) for d in deltas):
            return share_delta_ci([float(d > 0) for d in deltas], [float(d < 0) for d in deltas])
        if self.kind == "coverage" and all(0 <= x <= 1 for pair in pairs for x in pair):
            return share_delta_ci([v for v, _ in pairs], [b for _, b in pairs])
        return mean_ci(deltas)

    def versus(self, arm: str, baseline: str) -> Dict[str, Any]:
        pairs = [
            (v, b) for (q, a), v in self.scores.items()
            if a == arm and v is not None and (b := self.scores.get((q, baseline))) is not None
        ]
        wins = sum(1 for v, b in pairs if v > b)
        losses = sum(1 for v, b in pairs if v < b)
        delta = self._interval(pairs)
        p = exact_binomial_two_sided(wins, wins + losses)
        return {
            "measure": self.name, "kind": self.kind, "gate": self.gate, "n": len(pairs), "delta": delta,
            "wins": wins, "losses": losses, "ties": len(pairs) - wins - losses, "p_sign": p,
            # Raw; label() replaces it with the Holm-adjusted call over the voting measures.
            "significant": p is not None and p < ALPHA,
            "sign": _sign(delta["mean"]),
        }


def votes(row: Dict[str, Any], *, require_validated: bool = False) -> bool:
    """Never a FAILed judge; with ``require_validated``, only judges that PASSED."""
    return row.get("gate") == "PASS" if require_validated else row.get("gate") != "FAIL"


def apply_holm(rows: Sequence[Dict[str, Any]], *, require_validated: bool = False) -> None:
    """Set ``votes``, ``p_holm`` and ``significant`` (Holm-adjusted, voters only) on each row."""
    voters = [r for r in rows if votes(r, require_validated=require_validated)]
    raw = [r["p_sign"] for r in voters]
    # Decided on the unrounded adjusted p; the 4-decimal one is for display.
    # Three tests at p=0.0166662 have Holm p 0.0499986, which displays as 0.05.
    exact = dict(zip(map(id, voters), adjust_pvalues(raw, method="holm", rounded=False), strict=True))
    for r, p in zip(voters, adjust_pvalues(raw, method="holm"), strict=True):
        r["p_holm"] = p
    for r in rows:
        r["votes"] = id(r) in exact
        r.setdefault("p_holm", None)
        p_exact = exact.get(id(r))
        r["significant"] = r["votes"] and p_exact is not None and p_exact < ALPHA


#: Marks the measure read from the answers file's own evaluations.
STORED = " (stored)"


def judge_of(measure: str) -> str:
    """The judge a measure ultimately rests on. ``X pairwise → Y`` reuses X's decided
    verdicts, so it counts as X's for the one-judge check, not as a second judge;
    ``X (stored)`` is X's scores as the arms run recorded them."""
    return measure.removesuffix(STORED).split(" → ")[0].removesuffix(" pairwise")


def label(rows: Sequence[Dict[str, Any]], *, require_validated: bool = False) -> str:
    """Verdict over the rows allowed to vote (see :func:`votes`), on Holm-adjusted p."""
    apply_holm(rows, require_validated=require_validated)
    rows = [r for r in rows if r["votes"]]
    if not any(r.get("n", 1) for r in rows):  # no voter compared a single question
        return "NOT MEASURED"
    # A row speaks only when its Holm-adjusted difference is significant (decide), and then for its direction.
    sig = {_DIRECTION[v] for r in rows if (v := decide(r["sign"], significant=r["significant"])) in _DIRECTION}
    if not sig:
        return "NO DETECTABLE EFFECT"
    if len(sig) == 2:
        return "JUDGE-DEPENDENT"
    direction = sig.pop()
    arrow = "+" if direction > 0 else "−"
    same = all(r["sign"] in (0, direction) for r in rows)
    judges = {judge_of(r.get("measure") or str(id(r))) for r in rows if r["significant"] and not _nan_mean(r)}
    single = len(judges) == 1
    return f"{'CONSISTENT' if same else 'LEANING'} {arrow}" + (" (one judge)" if single else "")


def stored_label(data: Union[Run, Dict[str, Any]]) -> str:
    """``provider/model (stored)`` from the file's judge fields, as ``--judges`` and
    ``judge-validity`` label the same judge; ``stored judge`` when the file does not
    say. Named that way, a validity report for the judge reaches its stored scores
    and a stored-plus-re-scored verdict from one judge reads "(one judge)"."""
    meta = data.meta if isinstance(data, Run) else data
    provider, model = meta.get("judge_provider"), meta.get("judge_model")
    return f"{provider}/{model}{STORED}" if provider and model else "stored judge"


def _unjoined(data: Dict[str, Any], key: str, *, skip_malformed: bool = False) -> Sequence[Record]:
    """The *key* (``answers`` or ``evaluations``) records of an arms run, not joined.

    Neither caller needs a join, and a join refuses repeated question ids, which
    older arms files hold (the runner's ``unknown_q`` fallback id). With
    *skip_malformed*, a record that does not parse is skipped instead of raised
    on (the reproducibility gate only looks for stored-material stamps).

    Takes the file's dict only: a :class:`Run` does not say which list it was
    loaded from, so reading ``key`` from it would silently return the wrong records.
    """
    if not isinstance(data, dict):
        raise TypeError(f"expected an arms file's dict, got {type(data).__name__}")
    items = data.get(key)
    if not isinstance(items, list):
        return []
    if not skip_malformed:
        return as_records(items, source=f"arms run {key}", kind=key)
    out: List[Record] = []
    for i, item in enumerate(items):
        try:
            out.append(as_record(item, source=f"arms run {key}", index=i, kind=key))
        except RecordError:
            continue
    return out


def unreproducible_arms(data: Dict[str, Any]) -> List[str]:
    """Arms whose stored scores saw treatment material the other measures will not.

    This is the gate for pairwise and checklist judges, which are shown the answers
    alone, so every arm the stored judge saw material for is unreproducible. A
    re-scored judge (``eval judge agreement --judges``) is gated per question instead, on
    what :meth:`JudgeContextStore.from_artifact` serves it.

    The arms run stores its judge's view of treatment material in ``judge_materials``
    (:mod:`dokimi.eval.judge_context`). ``eval judge agreement --judges`` gives its judge
    that same material by using the artifact's ``judge_materials``. Pairwise and
    checklist judges see the answers alone. In review, the same judge on the same
    answers read +24.2 (p 0.0006) with the full material (11,079 chars) and +1.4
    (p 0.65) with the 28-char snippet. A baseline arm has no material, so all judges
    see the same thing.
    """
    if isinstance(data, dict) and data.get("judge_context") == PROTOCOL_WITHHELD:
        return _unverified_withheld_arms([r for r in _unjoined(data, "evaluations", skip_malformed=True)
                                          if r.expected_outcome != ASK])
    kinds = {
        arm: (a.raw.get("metadata") or {}).get("arm_kind")
        for r in _unjoined(data, "answers", skip_malformed=True) for arm, a in arm_answers(r).items()
    }
    return sorted({
        arm for r in _unjoined(data, "evaluations", skip_malformed=True) for arm, s in arm_scores(r).items()
        if r.expected_outcome != ASK and s.raw.get("judge_context_source") == SOURCE_STORED
        and kinds.get(arm) != "baseline"
    })


def _unverified_withheld_arms(rows: Sequence[Record]) -> List[str]:
    """Arms whose scored rows do not establish that the judge saw empty material."""
    empty = digest_text("")
    evidence = ((SOURCE_STORED, empty), (SOURCE_WITHHELD, None))
    return sorted({
        arm for row in rows for arm, score in arm_scores(row).items()
        if score.aggregate is not None and (
            score.raw.get("judge_context_source"), score.raw.get("judge_context_sha256")
        ) not in evidence
    })


def stored_measure(data: Dict[str, Any], name: Optional[str] = None, *, source: str = "<input>") -> Optional[Measure]:
    """The aggregate the arms run itself recorded in its ``evaluations``, if it was judged.

    Only ``evaluations[].scores``: a legacy inline ``arms[name].evaluation`` and a
    binary file's condition scores are not this measure. Two scores for one id and
    arm are an :class:`InputError` naming *source* (older files' ``unknown_q`` rows).
    """
    m = Measure(name=name or stored_label(data), kind="aggregate")
    sources = set()
    numbered = [(i, r) for i, r in enumerate(_unjoined(data, "evaluations")) if r.expected_outcome != ASK]
    rows = [r for _, r in numbered]
    withheld = isinstance(data, dict) and data.get("judge_context") == PROTOCOL_WITHHELD
    no_stored = "Pass --no-stored to compare without these scores."
    if withheld and (unverified := _unverified_withheld_arms(rows)):
        raise InputError(f"withheld judge_context has no proof of empty material for {', '.join(unverified)}. "
                         f"{no_stored}")
    refuse_repeats(((i, r.question_id, [f"arm {arm!r}" for arm, s in arm_scores(r).items() if s.aggregate is not None])
                    for i, r in numbered), where=f"--answers {source} evaluations", hint=f". {no_stored}")
    for r in rows:
        for arm, s in arm_scores(r).items():
            if s.aggregate is not None:
                m.scores[(r.question_id, arm)] = float(s.aggregate)
                sources.add(not withheld and s.raw.get("judge_context_source") == SOURCE_STORED)
    # A mixed measure has no single context a validity PASS can cover.
    m.context = {frozenset({True}): "stored", frozenset({False}): "none"}.get(frozenset(sources), "mixed")
    return m if m.scores else None


def _number(x: Any) -> float:
    """A score or coverage from a result file: a finite JSON number, not a bool or a string.

    Raises TypeError, ValueError, or OverflowError for an integer past a float's range."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise TypeError(x)
    value = float(x)
    if not math.isfinite(value):
        raise ValueError(x)
    return value


def coverage_measure(checklist: Dict[str, Any], name: str, *, source: str = "<input>") -> Measure:
    """An `eval score checklist` report as a measure: each arm scores its coverage.

    Raises ValueError naming the first question that is not ``{question_id, arms: {arm:
    {coverage}}}`` with a finite number or null as the coverage, and :class:`InputError`
    naming *source* for two questions of one id that hold the same arm.
    """
    m = Measure(name=name, kind="coverage")
    held: List[Tuple[int, Any, List[str]]] = []
    for i, q in enumerate(checklist.get("questions") or []):
        try:
            qid, arms = q["question_id"], q["arms"]
            if qid is None or isinstance(qid, bool):
                raise TypeError(qid)
            for arm, v in arms.items():
                coverage = v.get("coverage")
                m.scores[(qid, arm)] = None if coverage is None else _number(coverage)
            held.append((i, qid, [f"arm {arm!r}" for arm in arms]))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise ValueError(f"questions[{i}] is not a checklist question: a question_id and an arms "
                             "object of {arm: {coverage: a finite number or null}}") from None
    refuse_repeats(held, where=f"--checklist {source}")
    return m


def pairwise_measure(pairwise: Dict[str, Any], name: str, baseline_arm: str) -> Measure:
    """An `eval score pairwise` report as a measure: the arm scores its verdict, the baseline 0.

    Raises ValueError naming the first verdict that is not an object with a finite number as
    its ``score``.
    """
    m = Measure(name=name, kind="pairwise")
    for arm, by_q in (pairwise.get("verdicts") or {}).items():
        if not isinstance(by_q, dict):
            raise ValueError(f"verdicts.{arm} is not an object of per-question verdicts")
        for qid, v in by_q.items():
            try:
                score = _number(v["score"])
            except (KeyError, TypeError, ValueError, OverflowError):
                raise ValueError(f"verdicts.{arm}.{qid} has no score that is a finite number") from None
            m.scores[(qid, arm)] = score
            m.scores[(qid, baseline_arm)] = 0.0
    return m


def scored_answers(
    records: Sequence[RecordLike], arms: Optional[Sequence[str]] = None, *, source: str = "<input>",
) -> List[Tuple[Record, str, Answer, str]]:
    """The (record, arm, answer, question) answers :func:`score_measure` sends to a judge.

    Ask rows are outside this comparison. Pure: no judge call. Raises :class:`EmptyQuestionError` for a record with an
    answer to score and no question text; a record with only empty answers is
    skipped, not refused. Two answers for one id and arm are an :class:`InputError` naming *source*.
    """
    scored = [
        (i, r, arm, a)
        for i, r in enumerate(as_records(records, source="answers", kind="answers"))
        if r.expected_outcome != ASK
        for arm, a in arm_answers(r).items()
        if a.text and (arms is None or arm in arms)
    ]
    refuse_repeats(((i, r.question_id, (f"arm {arm!r}",)) for i, r, arm, _ in scored), where=f"--answers {source}")
    return [(r, arm, a, require_question_text(r.raw, i)) for i, r, arm, a in scored]


def score_measure(
    records: Sequence[RecordLike], scorer: Scorer, *, name: str, library: str,
    arms: Optional[Sequence[str]] = None, concurrency: int = 1,
    progress: Optional[Callable[[int, int], None]] = None,
    ground_truth: Optional[Dict[str, str]] = None,
    store: Optional[JudgeContextStore] = None,
) -> Measure:
    """Score every answer-mode response; with ``ground_truth`` (question_id -> text), grounded.

    Grounding in the golden set's expected points narrowed the spread across
    judges: on the perf skill arm, Haiku, gpt-oss and Sonnet 5 spanned
    -3.4..+2.3 ungrounded (only Haiku significant, raw p=0.024, against the arm)
    and +0.3..+2.3 grounded (none against it).

    Each answer's context comes from the arms run's own resolver
    (:meth:`~dokimi.eval.judge_context.JudgeContextStore.resolve_with_source`)
    over *store* — pass ``JudgeContextStore.from_artifact(data)`` and the judge
    sees what the arms run's judge saw. In arm mode answers with missing material
    fall back to their report snippets. A withheld run always shows no material.
    """
    store = store if store is not None else JudgeContextStore()
    jobs = []
    stored_flags: set = set()  # per answer: True if the judge saw stored material
    for r, arm, a, question in scored_answers(records, arms):
        context, source = store.resolve_with_source(r.question_id, arm, dict(a.raw))
        stored_flags.add(store.mode != JUDGE_CONTEXT_BASELINE and source == SOURCE_STORED)
        jobs.append((r.question_id, arm, question, a.text, context))

    def one(job):
        qid, arm, question, answer, context = job
        try:
            return (qid, arm), float(
                scorer(library, question, answer, (ground_truth or {}).get(qid), context)
            ), None
        except Exception as exc:  # noqa: BLE001 - an unscored answer drops out of the pairing, it does not kill the run
            return (qid, arm), None, _reason(exc)

    if not stored_flags:
        context_label = "none"
    elif stored_flags == {True}:
        context_label = "stored"
    elif stored_flags == {False}:
        context_label = "none"
    else:
        context_label = "mixed"  # some answers fell back to snippets: no single-context PASS describes it
    m = Measure(name=name, kind="grounded" if ground_truth else "aggregate", context=context_label,
                asked=len(jobs))
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        for i, (key, value, error) in enumerate(pool.map(one, jobs), 1):
            m.record(key, value, error)
            if progress:
                progress(i, len(jobs))
    # One line per measure, not one per call: with no key or a dead endpoint every
    # call fails the same way, and the measure would otherwise read NOT MEASURED
    # with no reason anywhere.
    if m.unscored:
        logger.warning("%s", m.unscored_note())
    return m


def _reason(exc: Exception) -> str:
    """The first line of *exc*'s message, led by its type unless the message names it (litellm's do)."""
    text = next(iter(str(exc).strip().splitlines()), "")
    kind = type(exc).__name__
    if not text:
        return kind
    return text if kind in text else f"{kind}: {text}"


def _short(name: str) -> str:
    """Display form of a judge label: drop provider prefixes and vendor namespaces."""
    name = re.sub(r"\b[a-z][a-z-]*/", "", name)
    return re.sub(r"\b(us\.anthropic\.claude-|openai\.)", "", name)


@dataclass
class CrossJudgeReport:
    baseline_arm: str
    measures: List[Measure] = field(default_factory=list)
    #: Only gate-passing measures vote. On the Opus-answer perf run the stored
    #: (never validated) judge said +3.2 and the only gate-passing judge −0.27,
    #: which reads JUDGE-DEPENDENT unless the unvalidated vote is dropped.
    require_validated: bool = False

    def apply_validity(self, validity: Sequence[Dict[str, Any]]) -> List[str]:
        """Mark measures with their judge's gate result; returns validity labels that matched nothing.

        ``validity`` holds ``eval judge validate`` summaries. A PASS marks the
        absolute or pairwise measure of the same judge label and the same
        context (``none`` or ``stored``; a report without ``context`` counts as
        ``none``): the gate only validated the setting it ran in. A FAIL reaches
        every measure of that judge label, in any context, including its
        grounded and checklist-coverage measures — a judge that cannot order
        damaged answers in one setting is not trusted to vote in another. A
        PASS does not carry over to grounded or coverage measures: those stay
        unvalidated. A label that matched a measure only in another context is
        returned with a note naming both contexts. A FAIL is never overwritten
        by a PASS, so the result does not depend on the order of ``validity``.
        """
        unmatched = []
        for v in validity:
            passed = bool(v.get("passed"))
            v_context = v.get("context", "none")
            v_judge = v.get("judge")
            hits = 0
            other_contexts = set()
            for m in self.measures:
                m_name = m.name.removesuffix(STORED)
                if m_name != v_judge:
                    continue
                if not passed:
                    # Every kind and context, independent of whether the same judge also has
                    # an aggregate measure here: --grounded without --both, or --checklist
                    # alone, leaves only those, and a FAIL has to reach them all the same.
                    m.gate = "FAIL"
                    hits += 1
                elif m.kind not in ("aggregate", "pairwise"):
                    # A PASS never validates grounded or coverage measures, so their context
                    # says nothing about this PASS.
                    continue
                elif m.context != v_context:
                    # A PASS validates only the (label, context) it was measured in.
                    other_contexts.add(m.context)
                elif m.kind in ("aggregate", "pairwise"):
                    # A FAIL is final: a PASS never lifts it, whichever report came first.
                    if m.gate != "FAIL":
                        m.gate = "PASS"
                    hits += 1
            if not hits:
                unmatched.append(
                    f"{v_judge} (report context {v_context}; its measures are "
                    f"{', '.join(sorted(other_contexts))})" if other_contexts else str(v_judge))
        return unmatched

    def summary(self) -> Dict[str, Any]:
        arms = sorted({a for m in self.measures for (_, a) in m.scores} - {self.baseline_arm})
        out = {}
        for arm in arms:
            rows = [m.versus(arm, self.baseline_arm) for m in self.measures]
            out[arm] = {"label": label(rows, require_validated=self.require_validated), "rows": rows}
        return {"baseline_arm": self.baseline_arm, "measures": [m.name for m in self.measures], "arms": out}

    def format_markdown(self) -> str:
        s = self.summary()
        lines = [
            "## Verdict robustness",
            "",
            f"Every arm against `{s['baseline_arm']}`, under each judge and axis. A verdict that holds under "
            "one judge only is a property of that judge. Gate: the judge's own `eval judge validate` result; "
            "a measure whose judge failed it (✗) is shown but does not vote"
            + (", and neither does an unvalidated one (—)." if self.require_validated else "."),
            "",
            "| Arm | Verdict | Measure | Gate | Δ | 95% CI | W/L/T | p (sign) | p (Holm) |",
            "| --- | --- | --- | :---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for arm, r in s["arms"].items():
            for i, row in enumerate(r["rows"]):
                d = row["delta"]
                fmt = "{:+.3f}" if row["kind"] in ("coverage", "pairwise") else "{:+.1f}"
                ends = "open" if d["lo"] is None else f"{fmt.format(d['lo'])}, {fmt.format(d['hi'])}"
                ci = f"[{ends}]" if row["n"] else ""
                p = "" if row["p_sign"] is None else f"{row['p_sign']:.3g}"
                if not row["votes"]:
                    ph = "does not vote"
                else:
                    ph = "" if row["p_holm"] is None else f"{row['p_holm']:.3g}" + (" *" if row["significant"] else "")
                lines.append(
                    f"| {'`' + arm + '`' if i == 0 else ''} | {'**' + r['label'] + '**' if i == 0 else ''} | "
                    f"{row['kind']} · {_short(row['measure'])} | "
                    f"{ {'PASS': '✓', 'FAIL': '✗'}.get(row['gate'] or '', '—') } | "
                    f"{fmt.format(d['mean']) if d['mean'] is not None else '—'} | {ci} | "
                    f"{row['wins']}/{row['losses']}/{row['ties']} | {p} | {ph} |"
                )
        lines += ["", "\\* p < 0.05 after Holm over the measures that vote on the arm; two-sided sign test "
                  "over questions."]
        lines += ["\n" + m.unscored_note(f"`{m.name}`") for m in self.unscored()]
        return "\n".join(lines) + "\n"

    def unscored(self) -> List[Measure]:
        """The measures whose judge returned no score for some answer."""
        return [m for m in self.measures if m.unscored]

    def to_dict(self) -> Dict[str, Any]:
        return {"schema_version": "cross_judge.v1", "summary": self.summary(), "unscored": [
            {"measure": m.name, "kind": m.kind, "asked": m.asked, "unscored": m.unscored,
             "first_error": m.first_error} for m in self.unscored()]}
