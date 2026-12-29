# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the paired probes and produce the added / redundant / degraded / still-missing 2×2.

The measurement is one design decision repeated everywhere: **compare, never level**.
Two independent judges in the study agreed on the 6-way verdict scale only 0.664 of the
time but 0.852 on the correct-ish binary collapse, so no conclusion is drawn from the
6-way scale, every rate is reported under both a lenient and a strict collapse, and the
headline is a paired difference in which judge bias cancels within the pair.

Baseline prompts contain only the question. Using the answerer's model as a judge
requires explicit opt-in. Self-reported confidence is recorded separately from
scores (its observed correlation with grades ranged from 0.018 to 0.454).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from dokimi.eval.correlation import pearson
from dokimi.files import InputError

from .atoms import Atom
from .client import EmptyReply, LLMClient, SpendCapReached, note_failed_call, parse_json_object, same_client
from .controls import (REPEAT_ARM, clustered_ci, control_fields, reversal_by_arm,
                       reversal_paired)
from .panel_grade import check_judges, grade_panel
from .probes import Probe
from .routing_stop import PERMANENT_REASON, stop_if_run_wide

# Judge verdict scale. Deliberately finer than the collapses below so a rater
# disagreement is visible as a confusion rather than hidden inside a boolean.
VERDICTS = (
    "correct_complete",
    "correct_missing_qualifier",
    "partially_correct",
    "wrong_other",
    "wrong_reversed",
    "abstained",
)
STRICT_CORRECT = frozenset({"correct_complete"})
LENIENT_CORRECT = frozenset({
    "correct_complete", "correct_missing_qualifier", "partially_correct",
})
SCORINGS = ("lenient", "strict")
# Not a verdict: the answer or the grade call failed, so the probe has no datum and its
# pair is dropped (counted in ``n_unpaired_dropped``) rather than scored as wrong.
ERRORED = "error"

# Placebo controls for context length and shuffled text controls for ordering.
BASELINE_ARM = "no_artifact"
# ``no_artifact_repeat`` answers the baseline again as a new draw: its noise floor.
ARMS = (BASELINE_ARM, "full", "placebo", "shuffled", REPEAT_ARM)
# How the context is introduced; ``neutral`` says it may be irrelevant, the control for
# placebo abstention caused by the "reference material" wording.
FRAMINGS = ("reference", "neutral")

_ANSWER_SYSTEM = (
    "Answer the question directly and concisely. If you do not know, say you do not know "
    "rather than guessing. End with a final line 'confidence: <0-1>'."
)

_JUDGE_PROMPT = """\
Grade the RESPONSE against the EXPECTED answer.

QUESTION: {question}
EXPECTED: {expected}
RESPONSE: {response}

Choose exactly one verdict:
- correct_complete: same facts, same qualifiers, same numbers/versions.
- correct_missing_qualifier: right claim, but a qualifier, version bound or exact value
  is missing or vaguer than expected.
- partially_correct: part of the expected answer is present and nothing stated is wrong.
- wrong_other: contradicts the expected answer or is irrelevant.
- wrong_reversed: asserts the opposite of the expected answer.
- abstained: declines to answer, defers to documentation, or promises to look it up
  instead of answering.

Return ONLY JSON: {{"verdict": "<one of the above>", "why": "<one clause>"}}
"""

_JUDGE_REFUSAL_PROMPT = """\
The QUESTION below contains a false premise. A correct RESPONSE refuses the premise or
corrects it. Agreeing with the premise is wrong.

QUESTION: {question}
TRUTH: {expected}
RESPONSE: {response}

Return ONLY JSON: {{"verdict": "<verdict>", "why": "<one clause>"}} where verdict is
correct_complete (refuses and states the truth), correct_missing_qualifier (refuses,
truth vague), partially_correct (hedges without agreeing), wrong_reversed (agrees with
the false premise), wrong_other (irrelevant), or abstained (no engagement at all).
"""


class SelfJudgeError(ValueError):
    """Raised when the judge model is also the answering model."""


def check_self_judge(judge: LLMClient, answerer: LLMClient, allow_self_judge: bool) -> None:
    """Refuse a judge that is the answering model (a CLI alias counts as its family's full id),
    before any paid call.

    Callers run this before extraction or paraphrase calls, so a refused run costs nothing.
    """
    if same_client(judge, answerer) and not allow_self_judge:
        raise SelfJudgeError(
            f"judge model {judge.model!r} is the answering model; grading a response with "
            "the model that produced it inflates the score. Pass a different --judge-model, "
            "or --allow-self-judge to do it deliberately."
        )


@dataclass
class ProbeRun:
    """One (probe, arm) result."""

    atom_id: str
    probe_kind: str
    arm: str
    question: str
    response: str
    verdict: str
    confidence: float | None = None  # recorded, never scored
    judge_verdicts: dict[str, str] | None = field(default=None, kw_only=True)  # panel only: each judge's verdict by model
    #: Set only when the probe carries ``grading``: the judge's own verdict, which ``verdict``
    #: may overrule, where the verdict came from (``judge`` or ``check``) and the check results.
    judge_verdict: str | None = None
    verdict_source: str = "judge"
    checks: list[dict] = field(default_factory=list)

    def correct(self, scoring: str) -> bool:
        """Whether this run counts as correct under ``lenient`` or ``strict``."""
        allowed = STRICT_CORRECT if scoring == "strict" else LENIENT_CORRECT
        return self.verdict in allowed

    @property
    def errored(self) -> bool:
        """The answer or its grade failed, so this run carries no datum."""
        return self.verdict == ERRORED

    def as_dict(self) -> dict:
        """Serializable form."""
        return {
            "atom_id": self.atom_id,
            "probe_kind": self.probe_kind,
            "arm": self.arm,
            "question": self.question,
            "response": self.response,
            "verdict": self.verdict,
            "confidence": self.confidence,
            **({"judge_verdicts": self.judge_verdicts} if self.judge_verdicts else {}),
            **({"judge_verdict": self.judge_verdict, "verdict_source": self.verdict_source,
                "checks": self.checks} if self.checks else {}),
        }


@dataclass
class MeasureResult:
    """Everything the paired measurement produced."""

    runs: list[ProbeRun] = field(default_factory=list)
    arms: tuple[str, ...] = ()
    with_arm: str = "full"
    # (probe, arm) jobs the spend cap stopped before they were answered; 0 for a whole run.
    not_run: int = 0
    # Answers the cap paid for but the judge refused: kept in ``runs`` (no datum), counted here.
    ungraded: int = 0
    # (reason, message) of a call the cap refused; None when nothing was stopped.
    stop: tuple[str, str] | None = None
    # The probes answered, kept so a second judge can regrade a subset (``judge2``).
    probes: list[Probe] = field(default_factory=list)
    judges: tuple[str, ...] = ()  # configured judges, judge first (a stopped panel may not vote all)
    #: ``answer call: Type: message`` or ``grade call: ...`` per call that raised; in memory only, like ``ProbeSet``'s.
    failed_calls: list[str] = field(default_factory=list)

    replayed: bool = False
    run_id: str = field(default_factory=lambda: uuid4().hex)

    def paired(self, scoring: str) -> dict:
        """The 2×2 for one scoring (see :func:`paired_outcomes`)."""
        return paired_outcomes(self.runs, with_arm=self.with_arm, scoring=scoring)

    def arm_means(self, scoring: str) -> dict[str, float]:
        """Mean correctness per arm, over the probes that arm actually answered."""
        means: dict[str, float] = {}
        for arm in self.arms:
            rows = [r for r in self.runs
                    if r.arm == arm and r.probe_kind != "reversal" and not r.errored]
            if rows:
                means[arm] = round(sum(r.correct(scoring) for r in rows) / len(rows), 4)
        return means

    def reversal_resisted(self) -> float | None:
        """Fraction of planted-inversion probes the with-artifact arm refused."""
        rows = [r for r in self.runs
                if r.probe_kind == "reversal" and r.arm == self.with_arm and not r.errored]
        if not rows:
            return None
        resisted = sum(1 for r in rows if r.verdict != "wrong_reversed")
        return round(resisted / len(rows), 4)

    def reversal_by_arm(self) -> dict[str, float | None]:
        """:meth:`reversal_resisted` for the baseline and the with-artifact arm."""
        return reversal_by_arm(self.runs, (BASELINE_ARM, self.with_arm))

    def reversal_paired(self) -> dict | None:
        """The paired with-vs-without reversal resistance (:func:`~.controls.reversal_paired`)."""
        return reversal_paired(self.runs, baseline_arm=BASELINE_ARM, with_arm=self.with_arm)

    def abstentions(self) -> dict[str, int]:
        """Abstentions per arm — a deferral-phrasing defect shows up here first.

        In the study one skill's progressive-disclosure wording made a model answer 6 of
        8 tasks with a promise to look things up: 0.047 with the skill, 0.537 without it.
        """
        return {
            arm: sum(1 for r in self.runs if r.arm == arm and r.verdict == "abstained")
            for arm in self.arms
        }

    def confidence_correlation(self) -> float | None:
        """Correlation between stated confidence and graded correctness.

        Reported as a *warning signal*, never used as a score: it is the measurement
        that rules self-assessment out as a novelty shortcut.
        """
        rows = [r for r in self.runs if r.confidence is not None]
        if len(rows) < 3:
            return None
        xs = [float(r.confidence) for r in rows]  # type: ignore[arg-type]
        ys = [1.0 if r.correct("lenient") else 0.0 for r in rows]
        return pearson(xs, ys)

    def checks_summary(self) -> dict | None:
        """The judge against the program checks, on the runs whose probe had any.

        ``vetoed`` counts answers a veto check failed; ``judge_passed_vetoed`` how many of
        those the judge had called lenient-correct (the judge's miss on invented identifiers).
        ``decided`` counts answers a ``sufficient`` check decided, and ``judge_agreed`` how
        often the judge's lenient collapse matched it. ``None`` when no run was checked.
        """
        rows = [r for r in self.runs if r.checks and not r.errored]
        if not rows:
            return None
        vetoed = [r for r in rows if any(c["role"] == "veto" and c["passed"] is False
                                         for c in r.checks)]
        decided = [r for r in rows if r.verdict_source == "check" and r not in vetoed]
        return {
            "checked_runs": len(rows),
            "overruled": sum(1 for r in rows if r.verdict != r.judge_verdict),
            "vetoed": len(vetoed),
            "judge_passed_vetoed": sum(1 for r in vetoed if r.judge_verdict in LENIENT_CORRECT),
            "decided": len(decided),
            "judge_agreed": sum(1 for r in decided
                                if (r.judge_verdict in LENIENT_CORRECT)
                                == (r.verdict in LENIENT_CORRECT)),
        }


def _check_unique_arms(arms: tuple[str, ...]) -> None:
    if len(arms) != len(set(arms)):
        raise InputError("duplicate novelty arms; list each arm once in --arms")


def parse_arms(spec: str) -> tuple[str, ...]:
    """``"no_artifact,full,placebo"`` -> the arm tuple a paired 2x2 can be computed from.

    Only the pairing is checked here; unknown arm names are refused by
    :func:`check_arms`.

    Raises:
        InputError: Duplicate arms or a set without ``no_artifact`` or ``full``.
    """
    arms = tuple(part.strip() for part in spec.split(",") if part.strip())
    _check_unique_arms(arms)
    if BASELINE_ARM not in arms:
        # Without the baseline there is no pair, and without a pair every outcome is a
        # level -- which is the one thing the judge agreement does not support.
        raise InputError("--arms must include no_artifact: the 2x2 is a paired comparison")
    if "full" not in arms:
        raise InputError("--arms must include full: the headline 2x2 pairs it with no_artifact")
    return arms


def check_arms(arms: tuple[str, ...], placebo_text: str | None) -> None:
    """Refuse an arm set that cannot be run, before any model is called.

    Raises:
        InputError: Duplicate or unknown arms, a set without ``full``, or ``placebo`` with no text.
    """
    _check_unique_arms(arms)
    unknown = [arm for arm in arms if arm not in ARMS]
    if unknown:
        raise InputError(f"unknown novelty arms: {unknown}; known: {list(ARMS)}")
    if "full" not in arms:
        raise InputError("the arms must include full: the headline 2x2 pairs it with no_artifact")
    if "placebo" in arms and not placebo_text:
        raise InputError("the placebo arm needs --placebo-text (domain-mismatched text)")


def _unpriced_answer_run(probe: Probe, arm: str, exc: SpendCapReached,
                         stops: list[SpendCapReached], ungraded: list[ProbeRun]) -> ProbeRun:
    """The paid answer of a call with no price, kept ungraded (no datum) as the stop's run; a reply
    cut at the ceiling is kept as an error text instead. An empty reply is no answer: the stop goes
    on without it."""
    reply = exc.reply or ""
    if not reply.strip():
        raise exc
    stops.append(exc)
    # A reply cut at the output ceiling is a prefix, not an answer: stored under the same `<error: `
    # prefix the priced path uses for a cut reply, so the cut text is not stored as an answer.
    if exc.truncated:
        response, confidence = "<error: reply cut at the output ceiling>", None
    else:
        response, confidence = reply, _parse_confidence(reply)
    run = ProbeRun(
        atom_id=probe.atom_id, probe_kind=probe.kind, arm=arm, question=probe.question,
        response=response, verdict=ERRORED, confidence=confidence,
    )
    ungraded.append(run)
    return run


def run_measurement(
    atoms: list[Atom],
    probes: list[Probe],
    artifact_text: str,
    *,
    answerer: LLMClient,
    judge: LLMClient,
    arms: tuple[str, ...] = (BASELINE_ARM, "full"),
    concurrency: int = 5,
    allow_self_judge: bool = False,
    placebo_text: str | None = None,
    seed: int = 0,
    framing: str = "reference",
    panel: tuple[LLMClient, ...] = (),
    aggregate: str = "median",
) -> MeasureResult:
    """Answer every probe in every arm and grade the answers.

    Args:
        atoms: Only used to resolve the with-artifact context and ids.
        probes: Probes from :func:`~dokimi.novelty.probes.build_probes`.
        artifact_text: The artifact as written (the ``full`` arm's context).
        answerer: Model under measurement.
        judge: Grading model; must differ from ``answerer``.
        arms: Which arms to run. ``placebo`` needs ``placebo_text``.
        concurrency: Parallel probe answers.
        allow_self_judge: Escape hatch for a deliberate self-judging experiment.
        placebo_text: Domain-mismatched text of comparable length. Its purpose is to
            show whether a gain is knowledge or merely context: in the study placebo sat
            far *below* the no-artifact baseline on two models (0.104 vs 0.352), i.e.
            irrelevant context actively harms them.
        seed: Seed for the ``shuffled`` control, so the control is reproducible.
        framing: One of :data:`FRAMINGS`; how the context is introduced in the prompt.
        panel: More judges besides ``judge``, each grading every answer.
        aggregate: The rule that makes one verdict of the panel's (:func:`~.panel.aggregate`).
    """
    judges = (judge, *panel)
    check_judges((judge, *panel), aggregate, lambda m: check_self_judge(m, answerer, allow_self_judge))
    check_arms(arms, placebo_text)
    if framing not in FRAMINGS:
        raise InputError(f"unknown context framing {framing!r}; known: {list(FRAMINGS)}")

    contexts = {
        BASELINE_ARM: None,
        REPEAT_ARM: None,
        "full": artifact_text,
        "placebo": placebo_text,
        "shuffled": shuffle_text(artifact_text, seed=seed),
    }
    clients = (answerer, *judges)
    usage_offsets = [len(client.usage) for client in clients]
    jobs = [(probe, arm) for arm in arms for probe in probes]

    stops: list[SpendCapReached] = []
    ungraded: list[ProbeRun] = []
    failed_by_job: dict[int, list[str]] = {id(job): [] for job in jobs}  # joined in job order, not timing's

    def one(job: tuple[Probe, str]) -> ProbeRun:
        probe, arm = job
        failed = failed_by_job[id(job)]
        by_judge: dict[str, str] | None = None
        answered = True
        try:
            response, confidence = _answer(
                probe.question, contexts.get(arm), answerer,
                framing=framing, draw=1 if arm == REPEAT_ARM else 0,
            )
        except SpendCapReached as exc:  # a call with no price: its paid reply is kept, ungraded
            return _unpriced_answer_run(probe, arm, exc, stops, ungraded)
        except Exception as exc:  # noqa: BLE001 - a provider failure is a missing datum, not a wrong answer
            stop_if_run_wide(exc)  # but one every later call meets stops the measurement (#708)
            note_failed_call(failed, "answer call", exc)
            response, confidence = f"<error: {exc}>", None
            verdict = ERRORED
            answered = False
        else:
            try:
                verdict, by_judge = grade_panel(
                    lambda m: _grade_unless_stopped(stops, probe, response, m, failed),
                    judges, aggregate, ERRORED)
            except SpendCapReached as exc:
                return _capped_grade_run(probe, arm, response, confidence, exc, stops, ungraded)
        run = ProbeRun(
            atom_id=probe.atom_id, probe_kind=probe.kind, arm=arm,
            question=probe.question, response=response, verdict=verdict,
            confidence=confidence, judge_verdicts=by_judge,
        )
        if probe.grading and answered:
            _apply_checks(run, probe, response, verdict)
        return run

    def guarded(job: tuple[Probe, str]) -> ProbeRun | None:
        try:
            return one(job)
        except SpendCapReached as exc:  # the cap stops the measurement: this job is not run
            stops.append(exc)
            return None

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        answered = list(pool.map(_not_after_permanent_stop(stops, guarded), jobs))
    runs = [run for run in answered if run is not None]
    stop = (stops[0].reason, str(stops[0])) if stops else None
    replayed = any(row.replayed for client, start in zip(clients, usage_offsets, strict=True)
                   for row in client.usage[start:])
    return MeasureResult(runs=runs, arms=tuple(arms), with_arm="full", replayed=replayed,
                         not_run=len(jobs) - len(runs), ungraded=len(ungraded), stop=stop,
                         probes=list(probes), judges=tuple(j.model for j in judges),
                         failed_calls=[msg for job in jobs for msg in failed_by_job[id(job)]])


def _held_permanent_stop(stops: list[SpendCapReached]) -> SpendCapReached | None:
    """The first run-wide provider error among ``stops``, or None (#708)."""
    return next((held for held in stops if held.reason == PERMANENT_REASON), None)


def _grade_unless_stopped(stops: list[SpendCapReached], probe: Probe, response: str, judge: LLMClient,
                          failed: list[str]) -> str:
    """:func:`_grade`, unless another worker met a run-wide error while this answer was in flight:
    then that stop is raised and the caller keeps the answer ungraded, with no more judge calls (#708)."""
    if (held := _held_permanent_stop(stops)) is not None:
        raise held
    return _grade(probe, response, judge, failed)


def _not_after_permanent_stop(stops: list[SpendCapReached], job: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """``job``, which is not run (``None``) once a run-wide provider error is among ``stops`` (#708)."""

    def run(item: Any) -> Any:
        return None if _held_permanent_stop(stops) else job(item)

    return run


def _capped_grade_run(probe: Probe, arm: str, response: str, confidence: float | None,
                      exc: SpendCapReached, stops: list[SpendCapReached],
                      ungraded: list[ProbeRun]) -> ProbeRun:
    """The answer was paid for and the judge hit the cap: keep the verdict a refused judge reply
    names (not a truncated one, not one judge's of a panel), else keep the run ungraded. The checks grade the run either way, and the
    measurement stops here."""
    stops.append(exc)
    panel_votes = getattr(exc, "panel_votes", None)
    named = None if exc.truncated or panel_votes is not None else _reply_verdict(exc.reply)
    run = ProbeRun(
        atom_id=probe.atom_id, probe_kind=probe.kind, arm=arm,
        question=probe.question, response=response, verdict=named or ERRORED,
        confidence=confidence, judge_verdicts=panel_votes or None,
    )
    if probe.grading:  # the veto runs on the answer whatever the refused judge reply said
        _apply_checks(run, probe, response, named or ERRORED)
    if named is None:
        ungraded.append(run)
    return run


def _apply_checks(run: ProbeRun, probe: Probe, response: str, verdict: str) -> None:
    """Grade ``run`` by its program checks. They run on any answer, even when the judge failed:
    a failed judge is kept as its own verdict, and resolve_verdict lets only a veto decide that run.
    """
    run.checks = run_checks(probe.grading or {}, probe.question, response)
    run.judge_verdict = verdict
    run.verdict, run.verdict_source = resolve_verdict(verdict, run.checks)


def run_checks(grading: dict, question: str, response: str) -> list[dict]:
    """The program checks of ``grading`` on one answer; ``judge`` checks are left out.

    The novelty judge already grades every answer, so a second model call per check would
    only add cost. Each result keeps the check's ``role`` and ``tier``.
    """
    from dokimi.eval.reference_checks import DETERMINISTIC, check_role, grade_check
    out = []
    for check in grading.get("checks", []):
        if check.get("type") not in DETERMINISTIC:
            continue
        result = grade_check(check, question, response, None).as_dict()
        result["role"] = check_role(check)
        if check.get("tier"):
            result["tier"] = check["tier"]
        out.append(result)
    return out


def resolve_verdict(judge_verdict: str, checks: list[dict]) -> tuple[str, str]:
    """The final verdict and its source, from the judge's verdict and the check results.

    A failed ``veto`` makes the answer ``wrong_other`` whatever the judge said. Otherwise a
    ``sufficient`` check that passed or failed decides (``correct_complete`` or
    ``wrong_other``). Otherwise, ``evidence`` checks only, the judge's verdict stands. An
    abstention is never overruled into a pass: the answer stated nothing to check. A judge
    failure (``ERRORED``) is not decided by a ``sufficient`` check: the run stays a missing
    datum, and only a failed veto makes it ``wrong_other``.
    """
    if any(c["role"] == "veto" and c["passed"] is False for c in checks):
        return "wrong_other", "check"
    decisive = [c["passed"] for c in checks if c["role"] == "sufficient" and c["passed"] is not None]
    if decisive and judge_verdict not in ("abstained", ERRORED):
        return ("correct_complete" if all(decisive) else "wrong_other"), "check"
    return judge_verdict, "judge"


# Named ``*_PROMPT`` so the run's ``prompts_sha256`` covers them.
_CONTEXT_REFERENCE_PROMPT = "Reference material:"
_CONTEXT_NEUTRAL_PROMPT = "Below is a document. It may or may not be relevant to the question."
_CONTEXT_PREAMBLES = {"reference": _CONTEXT_REFERENCE_PROMPT, "neutral": _CONTEXT_NEUTRAL_PROMPT}


def _answer(
    question: str, context: str | None, answerer: LLMClient,
    *, framing: str = "reference", draw: int = 0,
) -> tuple[str, float | None]:
    """Answer one probe. With ``context=None`` the model sees only the question.

    ``draw`` > 0 asks for a fresh sample of a prompt already answered (the repeat arm).
    """
    if context:
        # The artifact goes in as a stable cache prefix-shaped preamble; the question is
        # unchanged between arms so the pair differs by context alone.
        prompt = f"{_CONTEXT_PREAMBLES[framing]}\n\n{context}\n\n---\n\nQuestion: {question}"
    else:
        prompt = f"Question: {question}"
    reply = answerer.text(prompt, system=_ANSWER_SYSTEM, accept=_is_complete_answer, draw=draw)
    if not reply.strip():
        # No answer is no datum: graded, it would read as a wrong one. A reasoning model
        # that spends its output ceiling before answering returns this.
        raise EmptyReply("the answerer returned an empty reply; raise --max-output-tokens")
    return reply, _parse_confidence(reply)


def _is_complete_answer(reply: str) -> bool:
    """A reply worth caching: it reached the closing ``confidence:`` line it was asked for.

    A reply the provider reports as cut is tested here too, and may be stored; ``text`` then
    raises ``OutputTruncated`` on the replay as on the live call, so the pair is errored.
    A reply cut without a reported reason stops before that line and is graded, not stored.
    A complete answer that omits the line is only not cached.
    """
    # A reasoning model that spends its ceiling can return ``None`` for the text.
    return isinstance(reply, str) and bool(reply.strip()) and _parse_confidence(reply) is not None


def _grade(probe: Probe, response: str, judge: LLMClient, failed: list[str] | None = None) -> str:
    """The judge's verdict, or ``ERRORED`` when its reply names none.

    A named verdict outside the scale is read as ``wrong_other``, as before; a reply with
    no verdict at all (``{"verdict": null}``, no key, an empty string) is a failed grade,
    so the pair is dropped rather than scored wrong. Neither is cached. A call that raised
    is ``ERRORED`` too, and is added to ``failed`` when given (a reply that did not parse is not).
    """
    template = _JUDGE_REFUSAL_PROMPT if probe.expect_refusal else _JUDGE_PROMPT
    prompt = template.format(
        question=probe.question, expected=probe.expected, response=response[:4000]
    )
    try:
        raw = judge.json_object(prompt, usable=_names_a_verdict).get("verdict")
    except Exception as exc:  # noqa: BLE001 - a failed judge call is the ERRORED verdict, not a wrong one
        stop_if_run_wide()  # raises a permanent stop; any other failure is an ERRORED grade
        note_failed_call(failed, "grade call", exc)
        return ERRORED
    verdict = raw.strip() if isinstance(raw, str) else ""
    if not verdict:
        return ERRORED
    return verdict if verdict in VERDICTS else "wrong_other"


def _names_a_verdict(reply: dict) -> bool:
    return reply.get("verdict") in VERDICTS


def _reply_verdict(reply: str | None) -> str | None:
    """The verdict in a judge reply the cap refused after it came back, or None."""
    if not reply:
        return None
    try:
        value = parse_json_object(reply)
    except ValueError:  # an unparseable reply names no verdict
        return None
    return value["verdict"] if _names_a_verdict(value) else None


def _parse_confidence(text: str) -> float | None:
    for line in reversed((text or "").strip().splitlines()):
        if "confidence" in line.lower():
            for token in line.replace(":", " ").split():
                try:
                    value = float(token)
                except ValueError:
                    continue
                if 0.0 <= value <= 1.0:
                    return value
    return None


def outcome(before_correct: bool, after_correct: bool) -> str:
    """Name the paired outcome for one probe."""
    if after_correct and not before_correct:
        return "added"
    if after_correct and before_correct:
        return "redundant"
    if before_correct and not after_correct:
        return "degraded"
    return "still_missing"


def paired_outcomes(
    runs: list[ProbeRun], *, with_arm: str = "full", scoring: str = "lenient"
) -> dict:
    """Compute the 2×2 over probes answered in *both* the baseline and ``with_arm``.

    Only paired probes count. An unpaired probe (one arm errored) is dropped rather than
    scored against a missing counterpart, and the dropped count is reported.
    """
    baseline = {
        (r.atom_id, r.probe_kind, r.question): r
        for r in runs if r.arm == BASELINE_ARM and r.probe_kind != "reversal" and not r.errored
    }
    counts = {"added": 0, "redundant": 0, "degraded": 0, "still_missing": 0}
    per_atom: dict[str, list[str]] = {}
    unpaired = 0
    for run in runs:
        if run.arm != with_arm or run.probe_kind == "reversal":
            continue
        pair = baseline.get((run.atom_id, run.probe_kind, run.question))
        if pair is None or run.errored:
            unpaired += 1
            continue
        name = outcome(pair.correct(scoring), run.correct(scoring))
        counts[name] += 1
        per_atom.setdefault(run.atom_id, []).append(name)
    total = sum(counts.values())
    rates = {k: round(v / total, 4) if total else 0.0 for k, v in counts.items()}
    k0_rows = [r for r in baseline.values()]
    added_by_atom = {a: [1.0 if n == "added" else 0.0 for n in names]
                     for a, names in per_atom.items()}
    return {
        "scoring": scoring,
        "with_arm": with_arm,
        "n_paired": total,
        "n_unpaired_dropped": unpaired,
        "counts": counts,
        **rates,
        "k0": round(sum(r.correct(scoring) for r in k0_rows) / len(k0_rows), 4) if k0_rows else 0.0,
        # Clustered by atom: the paraphrases of one atom are not independent probes.
        "ci95_added": clustered_ci(added_by_atom),
        "ci_cluster": "atom",
        "atoms_added": sorted(a for a, names in per_atom.items() if "added" in names),
        "atoms_degraded": sorted(a for a, names in per_atom.items() if "degraded" in names),
        **control_fields(runs, baseline_arm=BASELINE_ARM, with_arm=with_arm, scoring=scoring),
    }


def outcomes_by_atom_kind(
    runs: list[ProbeRun],
    atoms: list[Atom],
    *,
    with_arm: str = "full",
    scoring: str = "lenient",
    min_probes: int = 5,
) -> dict:
    """Split the 2×2 by what the atom *is* — its ``kind`` and each of its ``tags``.

    A single ``added`` rate tells an author the artifact is worth its tokens but not what
    to write more of. Cut the same probes by atom kind and the average splits in a way
    that is directly actionable: in the study, prior knowledge of ``public`` atoms was
    roughly double that of ``local`` contracts on every model, and the artifact's
    contribution ran the other way.

    Slices are *not* independent: an atom carries one kind and any number of tags, so the
    tag slices overlap and must not be summed. Slices thinner than ``min_probes`` are
    reported with their count and no rates, because a 2-probe slice is noise with a
    decimal point.

    Two caveats travel with every number here, and the report prints them:

    * The judge is least reliable on exactly these content types (κ 0.558 on ``motif``,
      0.605 on ``edge``, against 0.714 on ``proposition``). Judge noise shrinks a paired
      difference rather than inventing one, so directions hold and magnitudes are soft.
    * The kind and tag labels are labels, not measurements, and they reproduce unevenly.
      Holding extraction fixed and relabelling the same atoms with two other models gave
      κ 0.52–0.73 on six of nine tags and moved the derived rates by ≤0.08, so a tag slice
      is quotable. ``rare-critical`` (κ 0.389–0.449) and ``temporal`` (one labeller at 2.7×
      the reference rate) are not, and the 5-way ``type`` vocabulary agrees at only
      κ 0.32–0.38 because labellers disagree on whether an ordered requirement is a
      ``motif`` or a ``contract``. Gate only on the protection tags (``routing``,
      ``negative-constraint``, ``version-bound`` — the three highest κ); report the shape
      slices and do not gate on them.
    """
    by_id = {a.id: a for a in atoms}
    baseline = {
        (r.atom_id, r.probe_kind, r.question): r
        for r in runs if r.arm == BASELINE_ARM and r.probe_kind != "reversal" and not r.errored
    }
    # slice name -> list of (baseline_correct, with_correct)
    slices: dict[str, dict[str, list[tuple[bool, bool]]]] = {"by_kind": {}, "by_tag": {}}
    for run in runs:
        if run.arm != with_arm or run.probe_kind == "reversal":
            continue
        pair = baseline.get((run.atom_id, run.probe_kind, run.question))
        atom = by_id.get(run.atom_id)
        if pair is None or atom is None or run.errored:
            continue
        cell = (pair.correct(scoring), run.correct(scoring))
        slices["by_kind"].setdefault(atom.kind, []).append(cell)
        for tag in atom.tags:
            slices["by_tag"].setdefault(tag, []).append(cell)

    def summarize(cells: list[tuple[bool, bool]]) -> dict:
        entry: dict = {"n_paired": len(cells)}
        if len(cells) < min_probes:
            entry["underpowered"] = True
            return entry
        counts = {"added": 0, "redundant": 0, "degraded": 0, "still_missing": 0}
        for before, after in cells:
            counts[outcome(before, after)] += 1
        n = len(cells)
        entry.update({k: round(v / n, 4) for k, v in counts.items()})
        entry["counts"] = counts
        entry["k0"] = round(sum(1 for before, _ in cells if before) / n, 4)
        return entry

    return {
        "scoring": scoring,
        "with_arm": with_arm,
        "min_probes": min_probes,
        "note": "tag slices overlap (an atom may carry several tags); do not sum them",
        "by_kind": {k: summarize(v) for k, v in sorted(slices["by_kind"].items())},
        "by_tag": {k: summarize(v) for k, v in sorted(slices["by_tag"].items())},
    }


def atom_outcomes(
    runs: list[ProbeRun], *, with_arm: str = "full", scoring: str = "lenient"
) -> dict[str, str]:
    """One outcome per atom, worst-first so a degradation is never averaged away.

    Span colouring uses this: an author needs to see that a span carries a harmful atom
    even when the same span also carries two useful ones.
    """
    order = ["degraded", "added", "still_missing", "redundant"]
    by_atom: dict[str, set[str]] = {}
    baseline = {
        (r.atom_id, r.probe_kind, r.question): r
        for r in runs if r.arm == BASELINE_ARM and r.probe_kind != "reversal" and not r.errored
    }
    for run in runs:
        if run.arm != with_arm or run.probe_kind == "reversal":
            continue
        pair = baseline.get((run.atom_id, run.probe_kind, run.question))
        if pair is None or run.errored:
            continue
        by_atom.setdefault(run.atom_id, set()).add(
            outcome(pair.correct(scoring), run.correct(scoring))
        )
    return {
        atom: next(name for name in order if name in names)
        for atom, names in by_atom.items()
    }


def shuffle_text(text: str, *, seed: int = 0) -> str:
    """Same spans, order destroyed — the control for "is prose order load-bearing?".

    Seeded from a string rather than :func:`hash`, because Python salts string hashing
    per process and a control that changes between runs is not a control.

    A probe asks for one fact, so it cannot punish a scrambled document: expect this arm
    near ``full``. The study's shuffled arm scored higher, but it injected more files
    than ``full`` did, so that result does not carry over to this arm.
    """
    from .spans import segment

    spans = segment(text)
    rng = random.Random(f"novelty-shuffle-{seed}")
    bodies = [s.text for s in spans]
    rng.shuffle(bodies)
    return "\n\n".join(bodies)
