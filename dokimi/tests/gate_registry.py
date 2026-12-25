# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The registry of the gates (#1779): one entry per comparison that a verdict, an exit code, a pass flag or a spend stop depends on.

tests/test_gate_nonfinite.py holds every entry to one property: a NaN as the value or as the threshold never gives a
pass, and an infinity passes only where the entry declares it. An entry's ``call`` builds the gate's input and calls
the package's code; it never replays an expression copied from the package. ``NOT_A_COMPARISON`` lists the checks
under ``dokimi/gate/`` that compare no number with a threshold. A PR that adds a comparison of this kind adds its entry.
"""

from __future__ import annotations

import argparse
import ast
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.cli_types import positive_usd
from dokimi.agent_run.variants import task_outcome
from dokimi.commands import agent_run
from dokimi.commands import baseline_regression as br
from dokimi.commands import eval_coverage
from dokimi.commands.lost_calls import panel_lost_exit
from dokimi.eval import arms_reps, grounding
from dokimi.eval.comparison_verdict import ComparisonVerdict, decide
from dokimi.eval.judge_validity import _variant_passes
from dokimi.eval.panel import JudgePanel, JudgeVote
from dokimi.eval.stats import describe_deltas
from dokimi.eval_coverage import CLASSES as COVERAGE_CLASSES
from dokimi.files import InputError
from dokimi.gate.critical_bands import _BAND_KEYS, check_critical_bands
from dokimi.gate.novelty_gate import evaluate_novelty
from dokimi.gate.regression import detect_regressions
from dokimi.gate.score_gate import check_gate
from dokimi.gate.trust_gate import evaluate_trust
from dokimi.gate.verdict import Verdict
from dokimi.harnesses.benchflow import parse_result
from dokimi.harnesses.verifier_reward import reward_in_file
from dokimi.memory.dream import meets_index_growth
from dokimi.metrics.usage import UsageRecord
from dokimi.records import records
from dokimi.report.visibility_report import qualify_usage
from dokimi.repos import ledger, static_findings
from dokimi.repos.grading import gate_ok
from dokimi.scorecard import build as scorecard
from dokimi.scorecard.visibility import _authority, meets_choice_threshold
from dokimi.spend import Spend, SpendCap, SpendCapReached
from dokimi.spend_preview import cap_refusal

Outcome = Literal["pass", "fail", "refused", "not measured"]
Direction = Literal["floor", "ceiling"]

NAN = float("nan")
INF = float("inf")
SPELLINGS: dict[str, float] = {"nan": NAN, "+inf": INF, "-inf": -INF}
INPUTS = tuple(f"{side}:{spelling}" for side in ("value", "threshold") for spelling in SPELLINGS)
GATE_DIR = Path(__file__).resolve().parents[1] / "dokimi" / "gate"
NOVELTY_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "artifacts" / "novelty.v1.json"


@dataclass(frozen=True)
class Entry:
    """One gate. ``call(value, threshold)`` returns the outcome; ``threshold`` is ``None`` for a bar that is a constant."""

    name: str
    where: str
    direction: Direction
    call: Callable[[float, float | None], Outcome]
    passing: float
    failing: float
    threshold: float | None
    #: The errors that make a call a refusal; any other exception is a crash and fails the test.
    refuses: tuple[type[BaseException], ...] = ()
    #: Infinite inputs that may pass, each with its reason (``value:+inf``: "+inf meets a floor").
    infinity: Mapping[str, str] = field(default_factory=dict)
    #: The names of the ``Check`` constructions under gate/ this entry covers (the ``name=`` or the building function).
    checks: tuple[str, ...] = ()
    #: False when the value is a count or a share of booleans, so it cannot be NaN or infinite: only the threshold side runs.
    value_side: bool = True
    #: For a ``guarded upstream:`` baseline row: a call of the guard with that input; True when the guard refuses it.
    guards: Mapping[str, Callable[[], bool]] = field(default_factory=dict)
    #: What the failing value gives: ``not measured`` for a measurement floor, where too little read is no fail.
    fails_as: Outcome = "fail"


def refused_by(call: Callable[[], object], *errors: type[BaseException]) -> bool:
    """Whether ``call`` raises one of ``errors`` with a message."""
    try:
        call()
    except errors as exc:
        return bool(str(exc))
    return False


def of_check(verdict: Verdict, name: str) -> Outcome:
    """A check's outcome. A check left out of the verdict reads as the verdict does: it passes when the verdict passes."""
    check = verdict.check(name)
    if check is None:
        return "pass" if verdict.passed else "fail"
    if not check.measured:
        return "not measured"
    return "pass" if check.passed else "fail"


def of_flag(passed: bool) -> Outcome:
    return "pass" if passed else "fail"


# ── gate/score_gate.py, gate/regression.py, gate/critical_bands.py ──────────────────────────────────────────────────

def _score_gate(value: float, threshold: float | None) -> Outcome:
    spec = {"future": {"hard_gate": {"enabled": True, "min_score": threshold}}}
    return of_check(check_gate({"score": value}, spec, "hard"), "score")


def _regression(key: str, which: str) -> Callable[[float, float | None], Outcome]:
    def call(value: float, threshold: float | None) -> Outcome:
        limits = {"score_drop_warn": 1e9, "score_drop_critical": 1e9, "metric_drop_warn": 1e9, "metric_drop_critical": 1e9}
        limits[which] = threshold  # type: ignore[assignment]
        verdict = detect_regressions({key: value}, {"thresholds": {"regressions": limits}})
        return of_check(verdict, key)
    return call


def _band(condition: str, key: str) -> Callable[[float, float | None], Outcome]:
    def call(value: float, threshold: float | None) -> Outcome:
        spec = {"critical_bands": {"fail_on": [{"condition": condition, "value": threshold}]}}
        return of_check(check_critical_bands({key: value}, spec), condition)
    return call


# ── gate/trust_gate.py ──────────────────────────────────────────────────────────────────────────────────────────────

def _rows(with_s: float = 70.0, without_s: float = 50.0, agree: float = 0.8, n: int = 20, hit: bool | None = None) -> list[dict]:
    rows: list[dict] = []
    for i in range(n):
        row: dict[str, Any] = {"question_id": f"q{i}", "with_docs": {"aggregate": with_s, "agreement_score": agree},
                               "without_docs": {"aggregate": without_s}}
        if hit is not None:
            row["retrieval_hit"] = hit
        rows.append(row)
    return rows


def _trust(check: str, build: Callable[[float], Any], key: str) -> Callable[[float, float | None], Outcome]:
    def call(value: float, threshold: float | None) -> Outcome:
        built = build(value)
        evaluations, multirun = built if isinstance(built, tuple) else (built, None)
        return of_check(evaluate_trust(evaluations, {key: threshold}, multirun), check)
    return call


def _every_second(value: float) -> list[dict]:
    rows = _rows()
    for row in rows[1::2]:
        row["with_docs"]["aggregate"] = value
    return rows


def _hits(share: float) -> list[dict]:
    first = round(20 * share)
    return [{**row, "retrieval_hit": i < first} for i, row in enumerate(_rows())]


def _recorded(share: float) -> list[dict]:
    """Every recorded retrieval outcome a hit; only the share ``share`` of the 20 rows records one."""
    return [{**row, "retrieval_hit": True} if i < round(20 * share) else row for i, row in enumerate(_rows())]


# ── gate/novelty_gate.py ────────────────────────────────────────────────────────────────────────────────────────────

def _art(**kw: Any) -> dict[str, Any]:
    return {"artifact": {"ref": "x"}, "model": "m", **kw}


def _novelty(check: str, build: Callable[[float], dict], key: str) -> Callable[[float, float | None], Outcome]:
    def call(value: float, threshold: float | None) -> Outcome:
        return of_check(evaluate_novelty(build(value), {key: threshold}), check)
    return call


def _kind_agreement(value: float) -> dict:
    row = {"arm": "a", "agreement": value, "n_atoms_multi_kind": 10, "n_agree": 5}
    return _art(items={"kind_agreement": {"a": row}})


def _unmeasured_share(value: float) -> dict:
    """A bundle whose readable words were read to the share ``1 - value`` (100 readable words, no entry point)."""
    bundle = {"include_resources": True, "entry_point_words": 0, "resource_words_on_disk": 100,
              "resource_words_measured": round(100 * (1 - value)), "coverage_basis": "readable"}
    return _art(bundle=bundle)


def _read_share(value: float) -> dict:
    """A capped-free artifact whose extraction read the share ``value`` of 100 tokens, 5% of what it read carrying nothing."""
    unread = round(100 * (1 - value))
    return _art(spans={"frac_carrying_nothing": 0.05, "n_unread": unread, "tokens_unread": unread, "tokens": 100})


def _multi_kind_atoms(value: float) -> dict:
    """An agreeing probe-kind row over ``value`` atoms asked by several kinds."""
    row = {"arm": "a", "agreement": 0.95, "n_atoms_multi_kind": int(value), "n_agree": int(value)}
    return _art(items={"kind_agreement": {"a": row}})


def _pairs_compared(value: float) -> dict:
    """A count of 0 conflicting atoms from a conflict check that compared the share ``value`` of 10 atom pairs."""
    return _art(categories={"harmful_conflicting": 0}, conflict_coverage={"pairs_compared": round(10 * value), "pairs_total": 10})


def _protection(value: float) -> dict:
    return _art(shortening=[{"strategy": "s", "safe": True, "protection": value}])


def _novelty_constant(check: str, build: Callable[[float], dict]) -> Callable[[float, float | None], Outcome]:
    def call(value: float, threshold: float | None) -> Outcome:
        return of_check(evaluate_novelty(build(value), {}), check)
    return call


# ── eval/, repos/, spend, harnesses/ ────────────────────────────────────────────────────────────────────────────────

def _judge_accuracy(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    return of_flag(_variant_passes({"gate_accuracy": value}, threshold))


def _coverage_floor(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    with pytest.MonkeyPatch.context() as patch:
        shares = {"weighted": value, "core_rare_critical": value, "rare_critical": value}
        patch.setattr("dokimi.eval_coverage.exact_shares", lambda report: shares)
        return of_flag(not eval_coverage._below({}, [("weighted", threshold)]))


def _coverage_floor_guard(text: str) -> Callable[[], bool]:
    return lambda: refused_by(lambda: eval_coverage._floor(f"weighted={text}"), argparse.ArgumentTypeError)


def _baseline_rows(score: float) -> list:
    return records([{"question_id": "q0", "with_docs": {"aggregate": score}, "without_docs": {"aggregate": 40.0}}],
                   kind="evaluations")


def _context_drop(value: float, threshold: float | None) -> Outcome:
    """``--max-context-drop``, read as the option reads it: through ``baseline_regression.threshold``."""
    limit = br.threshold(repr(threshold))
    args = argparse.Namespace(max_context_drop=limit, max_lift_drop=None, min_matched=None)
    try:
        br.check(args, _baseline_rows(80.0), _baseline_rows(value))
    except SystemExit as exc:
        if exc.code != 1:
            raise AssertionError(f"baseline_regression.check exited {exc.code!r}, not 1") from exc
        return "fail"
    return "pass"


def _grade_gate(value: float, threshold: float | None) -> Outcome:
    task = SimpleNamespace(raw={"gate": [{"metric": "m", "min": threshold}]})
    return of_flag(gate_ok(task, {"metrics": {"m": value}, "pass": True}))


def _spend_cap(value: float, threshold: float | None) -> Outcome:
    cap = SpendCap(threshold, spent_usd=0.0)
    cap.spent_usd = value
    try:
        cap.before_call("m")
    except SpendCapReached:
        return "fail"
    return "pass"


def _unpriced(cost: float) -> Callable[[], bool]:
    """``Spend.add`` counts a call whose cost is not a finite number of 0 or more as unpriced, adding no dollars."""
    def guard() -> bool:
        spend = Spend()
        spend.add(UsageRecord(cost_usd=cost))
        return spend.unpriced_calls == 1 and spend.spent_usd == 0.0
    return guard


def _index_growth(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    return of_flag(meets_index_growth(value, threshold))


def _cap_refusal(value: float, threshold: float | None) -> Outcome:
    return of_flag(cap_refusal(threshold, {"usd": value}, provider="") is None)


def _agent_run_stop(value: float, threshold: float | None) -> Outcome:
    """One finished session that cost ``value`` against ``--max-usd``: a stop before the next session is a fail."""
    stop = agent_run._spend_stop(threshold, None)
    assert stop is not None
    return "fail" if stop([{"cost_usd": value, "turns": 1}]) else "pass"


_VARIANT_OUTCOMES: dict[str, Outcome] = {"improved": "pass", "no_change": "fail", "regressed": "fail",
                                          "inconclusive": "not measured"}


def _variant_low(value: float, threshold: float | None) -> Outcome:
    """The lower end of an edit's task-effect interval against 0: ``improved`` is the pass."""
    return _VARIANT_OUTCOMES[task_outcome([value, value + 0.1], 1.0, tasks=2, constant=False)]


def _variant_high(value: float, threshold: float | None) -> Outcome:
    """The upper end against 0: ``regressed`` is the fail; an interval that is not a number is not measured."""
    outcome = task_outcome([value - 0.1, value], 1.0, tasks=2, constant=False)
    return "fail" if outcome == "regressed" else "not measured" if outcome == "inconclusive" else "pass"


def _variant_coverage(value: float, threshold: float | None) -> Outcome:
    """The paired coverage against MIN_PAIRED_COVERAGE: below it no outcome is read."""
    return "not measured" if task_outcome([0.1, 0.2], value, tasks=2, constant=False) == "inconclusive" else "pass"


def _variant_zero_width_tasks(value: float, threshold: float | None) -> Outcome:
    """The paired tasks of a zero-width interval against MIN_PAIRED_TASKS_ZERO_WIDTH: below it no outcome is read."""
    outcome = task_outcome([0.1, 0.1], 1.0, tasks=round(value), constant=True)
    return "not measured" if outcome == "inconclusive" else "pass"


def _grounded(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    row = {"question_id": "q", "with_docs": {"answer": "parallel tasks", "retrieved_docs": [{"snippet": "parallel tasks"}]}}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(grounding, "grounding_score", lambda answer, contexts: value)
        patch.setattr(grounding, "mean_ci", lambda scores, bounds: None)  # the aggregate is not the gate
        return of_flag(grounding.evaluate_grounding([row], threshold=threshold)["per_question"][0]["grounded"])


def _eps(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    return "fail" if decide(value, True, eps=threshold) is ComparisonVerdict.INCONCLUSIVE else "pass"


def _noise_floor(value: float, threshold: float | None) -> Outcome:
    comparison = {"test": {"significant_adjusted": True, "exact": {"delta_mean": value}},
                  "_exact": {"per_rep": [value, value], "floor": threshold}}
    verdict = arms_reps._verdict(comparison, 2)
    if verdict == arms_reps.INCONCLUSIVE:
        return "not measured"
    return of_flag(verdict == arms_reps.DIFFERS)


def _scores_dropped(function: Callable[[dict], object], score: float) -> Callable[[], bool]:
    """``rep_scores`` leaves out a cell whose score is not finite, so no delta or floor is made from it."""
    row = {"question_id": "q", "with_docs": {"aggregate": score}, "without_docs": {"aggregate": 40.0}}
    return lambda: function({"evaluations": [row]}) == {"q": {"without_docs": 40.0}}


def _read_as_no_score(score: float) -> Callable[[], bool]:
    """``records`` reads an aggregate that is not finite as no score, so the trust gate leaves that row out."""
    row = {"question_id": "q", "with_docs": {"aggregate": score}, "without_docs": {"aggregate": 40.0}}
    return lambda: records([row], kind="evaluations")[0].score("with_docs") is None


def _delta_has_no_verdict(delta: float) -> Callable[[], bool]:
    """``describe_deltas`` gives no p and no ``significant`` for a delta that is not finite, so no caller asks ``decide``."""
    return lambda: describe_deltas([0.3] * 8 + [delta], confidence=0.95, seed=0)["significant"] is None


def _schema_refuses(*path: str, value: float) -> Callable[[], bool]:
    """The ``novelty.v1`` schema: the stored artifact's number at ``path`` is refused by ``validate_artifact``."""
    def guard() -> bool:
        document = json.loads(NOVELTY_FIXTURE.read_text(encoding="utf-8"))
        validate_artifact("novelty", document)  # the fixture is valid, so the refusal below is the number's
        node = document
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node[path[-1]] = value
        return refused_by(lambda: validate_artifact("novelty", document), ArtifactValidationError)
    return guard


def _security_alpha(value: float, threshold: float | None) -> Outcome:
    """``value`` is the Fisher p of the arm's one class with a hit, Holm-adjusted over the nine non-critical classes;
    ``threshold`` the ``--alpha``."""
    from unittest import mock

    from dokimi.repos import security

    scans = [{"model": "m", "arm": arm, "findings": [{"rule": "world-writable"}]} for arm in ("base", "treat")]
    assert threshold is not None
    with mock.patch.object(security, "fisher_greater", return_value=value):
        report = security.compare_arms(scans, "base", threshold)
    return of_flag(not any(a["failed"] for a in report["arms"]))


def _ledger_alpha(value: float, threshold: float | None) -> Outcome:
    entry = {"error": None, "paired": 5, "unmeasured": 0, "mixed": False, "p": 0.01, "p_holm": value, "baseline": "b",
             "changed": 5, "delta": {"mean": 0.3}}
    assert threshold is not None
    verdict = ledger._verdict(entry, threshold)[0]
    return of_flag(verdict in (ledger.KEEP, ledger.REVIEW))


def _static_confirmed(value: float, threshold: float | None) -> Outcome:
    assert threshold is not None
    return of_flag(static_findings.group_state(5, 0, value, threshold) == "confirmed")


def _significant(value: float, threshold: float | None) -> Outcome:
    result = describe_deltas([0.3] * 8 + [value], confidence=0.95, seed=0)["significant"]
    return "not measured" if result is None else of_flag(bool(result))


def _benchflow_reward(value: float, threshold: float | None) -> Outcome:
    reward, _ = parse_result({"rewards": {"reward": value}})
    return "not measured" if reward is None else of_flag(reward >= 1.0)


_JSON_NUMBER = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}


def _reward_file(value: float, threshold: float | None) -> Outcome:
    token = _JSON_NUMBER.get(repr(value), repr(value))
    return of_flag(reward_in_file("reward.json", f'{{"reward": {token}}}'.encode()) >= 1.0)


def _visibility_reward(value: float, *, negative: bool) -> Outcome:
    context = dict(product="Demo", snapshot="a" * 64, scenario_tasks={"scenario": "task"},
                   task_input_sha256={"task": "b" * 64})
    oracle = dict(visibility=context, harnesses=["oracle"],
                  results=[dict(task="task", reward=1 if negative else value, metrics={})])
    control = dict(visibility=context, harnesses=["control"],
                   results=[dict(task="task", reward=value if negative else 0, metrics={})])
    return of_flag(qualify_usage(oracle, control)["task"])


_PLUS_INF_FLOOR = "`+inf` meets a floor"
_DROP_SKIP = ("`+inf` limit skips that grade for finite drops: detect_regressions' docstring, "
              "\"Callers can use ``+inf`` to skip the grade for finite drops\"")


_NO_SCORE_GUARDS = {f"value:{name}": _read_as_no_score(number) for name, number in SPELLINGS.items()}


def _scorecard_coverage(value: float, _: float | None) -> Outcome:
    rows = [scorecard._empty(number) for number in range(1, 6)]
    counts = {name: {"covered": 0, "total": 0} for name in COVERAGE_CLASSES}
    counts.update(core={"covered": 1, "total": 1}, branch={"covered": 0, "total": 1})
    weights = {**dict.fromkeys(COVERAGE_CLASSES, 0), "core": value, "branch": 1 - value}
    evidence = {"coverage": {"weights": weights, "by_class": counts}, "controls": {"source_mix": {"real": 1}}}
    scorecard._evals(rows, scorecard.Evidence(evidence, "coverage.json"))
    return of_flag(rows[4]["status"] == "PASS")


def _scorecard_authority(rank: float, _: float | None) -> Outcome:
    vendors = ("intel.com", "amd.com", "arm.com", "nvidia.com")[:int(rank) - 1]
    citations = ["https://example.org/docs", *(f"https://{host}/{page}" for host in vendors for page in ("docs", "guide"))]
    _, status, _ = _authority({"owner_sources": ["https://example.org"]}, 10, [{"citations": citations}], 10)
    return of_flag(status == "PASS")


def _input_saving(value: float, threshold: float | None) -> Outcome:
    from dokimi.tool_study.compare import saves_input

    assert threshold is not None
    return "pass" if saves_input(value, threshold) else "fail"


def _panel_exit(valid: tuple[int, ...]) -> Outcome:
    """``eval score panel``'s exit on one question per entry of ``valid``: that many of 3 panelists voted on it."""
    panel = JudgePanel(default_model="m", default_provider="anthropic")
    judged = [[panel._aggregate([JudgeVote("r", "m", "p", {}, "", 50.0 if i < n else None, panelist=i)
                                 for i in range(3)])] for n in valid]
    try:
        panel_lost_exit(panel.judges, judged, Path("panel.json"))
    except SystemExit as exc:
        if exc.code != 1:
            raise AssertionError(f"panel_lost_exit exited {exc.code!r}, not 1") from exc
        return "fail"
    return "pass"


def _entries() -> list[Entry]:
    refuse = (InputError,)
    plus_inf_value = {"value:+inf": _PLUS_INF_FLOOR}
    drops = {"value:+inf": "an infinite improvement is no drop: a delta at or above 0 grades OK"}
    drop_gates = [
        Entry(f"regression.{which}", f"dokimi.gate.regression.detect_regressions, {key} delta against {which}", "ceiling",
              _regression(key, which), passing=0.0, failing=-0.2, threshold=0.05, refuses=refuse,
              infinity={**drops, "threshold:+inf": _DROP_SKIP}, checks=("_regression_check",))
        for key, which in (("score", "score_drop_warn"), ("score", "score_drop_critical"),
                           ("coverage", "metric_drop_warn"), ("coverage", "metric_drop_critical"))]
    bands = [
        Entry(f"critical_bands.{condition}", f"dokimi.gate.critical_bands.check_critical_bands, {condition}", "floor",
              _band(condition, key), passing=0.9, failing=0.1, threshold=0.5, refuses=refuse, infinity=plus_inf_value,
              checks=("_band_check",))
        for condition, key in _BAND_KEYS.items()]
    trust = [
        Entry("trust.min_questions", "dokimi.gate.trust_gate.evaluate_trust, min_questions", "floor",
              _trust("min_questions", lambda v: _rows(n=int(v)), "min_questions"), 20, 5, 10, value_side=False,
              checks=("min_questions",)),
        Entry("trust.zero_score_fraction", "dokimi.gate.trust_gate.evaluate_trust, zero_score_fraction", "ceiling",
              _trust("zero_score_fraction", _every_second, "max_zero_fraction"), 70.0, 0.0, 0.2,
              checks=("zero_score_fraction",), guards=_NO_SCORE_GUARDS),
        Entry("trust.min_with_docs_avg", "dokimi.gate.trust_gate.evaluate_trust, min_with_docs_avg", "floor",
              _trust("min_with_docs_avg", _every_second, "min_with_docs_avg"), 70.0, 10.0, 50.0,
              checks=("min_with_docs_avg",), guards=_NO_SCORE_GUARDS),
        Entry("trust.min_delta", "dokimi.gate.trust_gate.evaluate_trust, min_delta", "floor",
              _trust("min_delta", _every_second, "min_delta"), 70.0, 0.0, -5.0,
              checks=("min_delta",), guards=_NO_SCORE_GUARDS),
        Entry("trust.score_cv", "dokimi.gate.trust_gate.evaluate_trust, score_cv", "ceiling",
              _trust("score_cv", _every_second, "max_cv"), 70.0, 5.0, 0.6, checks=("score_cv",), guards=_NO_SCORE_GUARDS),
        Entry("trust.inter_rater_agreement", "dokimi.gate.trust_gate.evaluate_trust, inter_rater_agreement", "floor",
              _trust("inter_rater_agreement", lambda v: _rows(agree=v), "min_agreement"), 0.9, 0.1, 0.5,
              checks=("inter_rater_agreement",)),
        Entry("trust.retrieval_hit_rate", "dokimi.gate.trust_gate.evaluate_trust, retrieval_hit_rate", "floor",
              _trust("retrieval_hit_rate", _hits, "min_retrieval_hit_rate"), 1.0, 0.0, 0.6, value_side=False,
              checks=("retrieval_hit_rate",)),
        Entry("trust.min_retrieval_coverage", "dokimi.gate.trust_gate.evaluate_trust, min_retrieval_coverage", "floor",
              _trust("retrieval_hit_rate", _recorded, "min_retrieval_coverage"), 1.0, 0.1, 0.5, value_side=False,
              checks=("retrieval_hit_rate",), fails_as="not measured"),
        Entry("trust.multirun_variance", "dokimi.gate.trust_gate.evaluate_trust, multirun_variance", "ceiling",
              _trust("multirun_variance", lambda v: (_rows(), [70.0, 70.0 + v]), "max_multirun_std"), 1.0, 20.0, 5.0,
              value_side=False, checks=("multirun_variance",)),
    ]
    novelty = [
        Entry("novelty.added_floor", "dokimi.gate.novelty_gate.evaluate_novelty, added_floor", "floor",
              _novelty("added_floor", lambda v: _art(paired={"lenient": {"added": v, "n_paired": 10}}), "min_added_lenient"),
              0.5, 0.01, 0.15, checks=("added_floor",),
              guards={"value:+inf": _schema_refuses("paired", "lenient", "added", value=INF)}),
        Entry("novelty.dead_tokens", "dokimi.gate.novelty_gate.evaluate_novelty, dead_tokens", "ceiling",
              _novelty("dead_tokens", lambda v: _art(spans={"frac_carrying_nothing": v}), "max_frac_carrying_nothing"),
              0.05, 0.9, 0.25, checks=("dead_tokens",)),
        Entry("novelty.min_frac_read", "dokimi.gate.novelty_gate.evaluate_novelty, dead_tokens (min_frac_read)", "floor",
              _novelty("dead_tokens", _read_share, "min_frac_read"), 0.95, 0.1, 0.5, value_side=False,
              checks=("dead_tokens",), fails_as="not measured"),
        Entry("novelty.min_atoms_for_kind_agreement",
              "dokimi.gate.novelty_gate.evaluate_novelty, probe_kind_agreement (min_atoms_for_kind_agreement)", "floor",
              _novelty("probe_kind_agreement", _multi_kind_atoms, "min_atoms_for_kind_agreement"), 10, 1, 5,
              value_side=False, checks=("probe_kind_agreement",), fails_as="not measured"),
        Entry("novelty.min_conflict_coverage", "dokimi.gate.novelty_gate.evaluate_novelty, harmful_atoms (min_conflict_coverage)",
              "floor", _novelty("harmful_atoms", _pairs_compared, "min_conflict_coverage"), 1.0, 0.1, 0.5, value_side=False,
              checks=("harmful_atoms",), fails_as="not measured"),
        Entry("novelty.probe_wording_fidelity.aggregate", "dokimi.gate.novelty_gate.evaluate_novelty, probe_wording_fidelity",
              "ceiling",
              _novelty("probe_wording_fidelity",
                       lambda v: _art(probes={"malformed_rate": v, "by_kind": {"para": {"malformed_rate": 0.0}}}),
                       "max_probe_malformed_rate"), 0.0, 0.9, 0.2, checks=("probe_wording_fidelity",)),
        Entry("novelty.probe_wording_fidelity.by_kind", "dokimi.gate.novelty_gate.evaluate_novelty, probe_wording_fidelity",
              "ceiling",
              _novelty("probe_wording_fidelity",
                       lambda v: _art(probes={"malformed_rate": 0.0, "by_kind": {"para": {"malformed_rate": v}}}),
                       "max_probe_malformed_rate"), 0.0, 0.9, 0.2, checks=("probe_wording_fidelity",)),
        Entry("novelty.probe_kind_agreement", "dokimi.gate.novelty_gate.evaluate_novelty, probe_kind_agreement", "floor",
              _novelty("probe_kind_agreement", _kind_agreement, "min_kind_agreement"), 0.95, 0.1, 0.8,
              checks=("probe_kind_agreement",),
              guards={"value:+inf": _schema_refuses("items", "kind_agreement", "a", "agreement", value=INF)}),
        Entry("novelty.span_citations_confirmed", "dokimi.gate.novelty_gate.evaluate_novelty, span_citations_confirmed",
              "floor",
              _novelty("span_citations_confirmed",
                       lambda v: _art(attribution={"carrier_confirmation": {"frac_located": v, "n_located": 1, "n_atoms": 2,
                                                                            "n_unlocated": 1}}), "min_frac_located"),
              0.95, 0.1, 0.8, checks=("span_citations_confirmed",),
              guards={"value:+inf": _schema_refuses("attribution", "carrier_confirmation", "frac_located", value=INF)}),
        Entry("novelty.artifact_coverage", "dokimi.gate.novelty_gate.evaluate_novelty, artifact_coverage", "ceiling",
              _novelty("artifact_coverage", _unmeasured_share, "max_unmeasured_outside_share"), 0.1, 0.9, 0.5,
              value_side=False, checks=("artifact_coverage",)),
        Entry("novelty.protection_invariant", "dokimi.gate.novelty_gate.evaluate_novelty, protection_invariant", "floor",
              _novelty_constant("protection_invariant", _protection), 1.0, 0.5, None,
              checks=("protection_invariant",)),
    ]
    elsewhere = [
        Entry("eval.judge_accuracy", "dokimi.eval.judge_validity._variant_passes (--min-accuracy)", "floor",
              _judge_accuracy, 0.95, 0.5, 0.8),
        Entry("eval.coverage_floor", "dokimi.commands.eval_coverage._below (eval coverage --min)", "floor",
              _coverage_floor, 0.9, 0.2, 0.5,
              guards={"threshold:nan": _coverage_floor_guard("nan")}),
        Entry("baseline_regression.max_context_drop", "dokimi.commands.baseline_regression.check (--max-context-drop)",
              "ceiling", _context_drop, 79.0, 10.0, 5.0, refuses=(argparse.ArgumentTypeError, InputError)),
        Entry("repos.gate_ok", "dokimi.repos.grading.gate_ok (a task's gate min)", "floor", _grade_gate, 0.9, 0.1, 0.5),
        Entry("repo_security.alpha", "dokimi.repos.security.compare_arms (a class's p_holm at or above --alpha passes)",
              "floor", _security_alpha, 0.5, 0.001, 0.05,
              infinity={"value:+inf": "a p of +inf is above any alpha: Holm caps it at 1, which passes as a p of 1 does"}),
        Entry("spend.cap", "dokimi.spend.SpendCap.before_call (--max-usd)", "ceiling", _spend_cap, 0.1, 2.0, 1.0,
              guards={"value:nan": _unpriced(NAN), "value:-inf": _unpriced(-INF),
                      "threshold:nan": lambda: refused_by(lambda: positive_usd("nan"), argparse.ArgumentTypeError)}),
        Entry("memory.dream_index_growth", "dokimi.memory.dream.meets_index_growth (--min-index-growth-bytes)",
              "floor", _index_growth, 6.0, 4.0, 5.0, refuses=(InputError,)),
        Entry("spend_preview.cap_refusal", "dokimi.spend_preview.cap_refusal (--max-usd before the first call)", "ceiling",
              _cap_refusal, 0.5, 3.0, 1.0),
        Entry("agent_run.spend_stop", "dokimi.commands.agent_run._spend_stop (--max-usd before each session)", "ceiling",
              _agent_run_stop, 0.1, 2.0, 1.0),
        Entry("agent_run.variant_improved", "dokimi.agent_run.variants.task_outcome (ci95 low above 0: improved)",
              "floor", _variant_low, 0.05, 0.0, None),
        Entry("agent_run.variant_regressed", "dokimi.agent_run.variants.task_outcome (ci95 high below 0: regressed)",
              "floor", _variant_high, 0.0, -0.05, None),
        Entry("agent_run.variant_coverage", "dokimi.agent_run.variants.task_outcome (paired coverage of 0.7)",
              "floor", _variant_coverage, 0.7, 0.69, None, value_side=False, fails_as="not measured"),
        Entry("agent_run.variant_zero_width_tasks",
              "dokimi.agent_run.variants.task_outcome (6 paired tasks for a zero-width interval)",
              "floor", _variant_zero_width_tasks, 6.0, 5.0, None, value_side=False, fails_as="not measured"),
        Entry("scorecard.coverage_threshold", "dokimi.scorecard.build._evals (minimum weighted coverage)", "floor",
              _scorecard_coverage, 0.7, 0.69, None),
        Entry("scorecard.usage_threshold", "dokimi.scorecard.build._usage_status (minimum usage)", "floor",
              lambda usage, _: of_flag(scorecard._usage_status([{"usage": usage, "false_success_rate": 0}]) == "PASS"),
              8.0, 7.9, None, value_side=False),
        Entry("scorecard.false_success_threshold", "dokimi.scorecard.build._usage_status (maximum false success)", "ceiling",
              lambda rate, _: of_flag(scorecard._usage_status([{"usage": 8, "false_success_rate": rate}]) == "PASS"),
              0.1, 0.11, None, value_side=False),
        Entry("scorecard.authority_rank", "dokimi.scorecard.visibility._authority (top-three citation rank)", "ceiling",
              _scorecard_authority, 3, 4, None, value_side=False),
        Entry("scorecard.choice_threshold", "dokimi.scorecard.visibility.meets_choice_threshold (Choice of 8.5)", "floor",
              lambda value, _: of_flag(meets_choice_threshold(value)), 8.5, 8.4, None),
        Entry("grounding.threshold", "dokimi.eval.grounding.evaluate_grounding (grounded flag)", "floor",
              _grounded, 0.9, 0.1, 0.5),
        Entry("comparison_verdict.eps", "dokimi.eval.comparison_verdict.decide (|delta| above eps)", "floor",
              _eps, 0.3, 0.0, 0.01,
              guards={"value:+inf": _delta_has_no_verdict(INF), "value:-inf": _delta_has_no_verdict(-INF)}),
        Entry("arms_reps.noise_floor", "dokimi.eval.arms_reps._verdict (|delta| above the noise floor)", "floor",
              _noise_floor, 0.3, 0.0, 0.01,
              guards={f"value:{name}": _scores_dropped(arms_reps.rep_scores, number) for name, number in SPELLINGS.items()}
                     | {"threshold:nan": _scores_dropped(arms_reps.rep_scores, NAN)}),
        Entry("ledger.alpha", "dokimi.repos.ledger._verdict (p_holm below alpha)", "ceiling",
              _ledger_alpha, 0.001, 0.5, 0.05),
        Entry("static_findings.confirmed", "dokimi.repos.static_findings.group_state (p_holm below alpha)", "ceiling",
              _static_confirmed, 0.001, 0.5, 0.05),
        Entry("stats.significant", "dokimi.eval.stats.describe_deltas (significant at ALPHA)", "floor",
              _significant, 0.3, -100.0, None),
        Entry("benchflow.reward", "dokimi.harnesses.benchflow.parse_result (reward of 1.0)", "floor",
              _benchflow_reward, 1.0, 0.0, None),
        Entry("visibility.oracle_reward", "dokimi.report.visibility_report.qualify_usage (oracle reward of one)", "floor",
              lambda value, _: _visibility_reward(value, negative=False), 1.0, 0.5, None),
        Entry("visibility.negative_reward", "dokimi.report.visibility_report.qualify_usage (negative reward of zero)", "ceiling",
              lambda value, _: _visibility_reward(value, negative=True), 0.0, 0.5, None),
        Entry("panel.question_quorum", "dokimi.commands.lost_calls.panel_lost_exit (a question below its quorum)", "floor",
              lambda value, _: _panel_exit((3, int(value))), 2, 1, None, value_side=False),
        Entry("panel.dead_panelist", "dokimi.commands.lost_calls.panel_lost_exit (a panelist with no valid vote)", "floor",
              lambda value, _: _panel_exit(tuple(3 if q < value else 2 for q in range(2))), 1, 0, None, value_side=False),
        Entry("verifier_reward.reward_file", "dokimi.harnesses.verifier_reward.reward_in_file (reward of 1.0)", "floor",
              _reward_file, 1.0, 0.0, None, refuses=(ValueError,)),
    ]
    score = Entry("score_gate.min_score", "dokimi.gate.score_gate.check_gate (future.hard_gate.min_score)", "floor",
                  _score_gate, 0.9, 0.3, 0.5, refuses=refuse, infinity=plus_inf_value, checks=("score",))
    saving = Entry("tool_study.input", "dokimi.tool_study.compare.saves_input", "ceiling",
                   _input_saving, passing=50, failing=150, threshold=100)
    return [score, saving, *drop_gates, *bands, *trust, *novelty, *elsewhere]


#: Checks under gate/ that compare no number with a threshold, each with the reason.
NOT_A_COMPARISON: dict[str, str] = {
    "order_independence": "passes when the shuffled control did not score as high as the artifact: a boolean the artifact carries",
    "value_is_measured": "passes when no candidate carries value_is_coverage_proxy: a boolean flag; the comparison "
                         "of value_coverage with 0.5 is made where the candidate is written (novelty/shorten.py), outside gate/",
}

ENTRIES: list[Entry] = _entries()
BY_NAME: dict[str, Entry] = {e.name: e for e in ENTRIES}


# ── the property ────────────────────────────────────────────────────────────────────────────────────────────────────

def _run(entry: Entry, value: float, threshold: float | None) -> Outcome:
    try:
        return entry.call(value, threshold)
    except entry.refuses as exc:
        if not str(exc):
            raise AssertionError(f"{entry.name}: {type(exc).__name__} is a refusal only with a message") from exc
        return "refused"


def outcomes(entry: Entry, name: str) -> set[Outcome]:
    """What the gate does with the non-finite input ``name`` (``value:nan``, ``threshold:+inf``)."""
    side, spelling = name.split(":")
    number = SPELLINGS[spelling]
    if side == "value":
        return {_run(entry, number, entry.threshold)}
    return {_run(entry, entry.passing, number), _run(entry, entry.failing, number)}


def inputs_of(entry: Entry) -> list[str]:
    return [i for i in INPUTS if (i.startswith("value:") and entry.value_side)
            or (i.startswith("threshold:") and entry.threshold is not None)]


def no_bar(entry: Entry, name: str) -> bool:
    """The two readings that need no declaration: a threshold of ``-inf`` on a floor and of ``+inf`` on a ceiling."""
    return name == ("threshold:-inf" if entry.direction == "floor" else "threshold:+inf")


# ── the collection under gate/ ──────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Construction:
    file: str
    line: int
    name: str  # the ``name=`` literal, else the function that builds the check


VERDICT_MODULE = "dokimi.gate.verdict"


def _check_spellings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """``(names, modules)`` that a file binds to the ``Check`` class or to the verdict module, by its imports."""
    names, modules = {"Check"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                if node.module == VERDICT_MODULE and alias.name == "Check":
                    names.add(alias.asname or alias.name)
                elif f"{node.module}.{alias.name}" == VERDICT_MODULE:
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == VERDICT_MODULE)
    return names, modules


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (head := _dotted(node.value)) is not None:
        return f"{head}.{node.attr}"
    return None


def _builds_check(node: ast.AST, names: set[str], modules: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name):
        return node.func.id in names
    return isinstance(node.func, ast.Attribute) and node.func.attr == "Check" and _dotted(node.func.value) in modules


def constructions(directory: Path = GATE_DIR) -> list[Construction]:
    """Every ``Check(...)`` under ``directory`` (bare, aliased on import or through the verdict module): its ``name=`` when
    that is a string literal, else the building function."""
    found: list[Construction] = []
    for path in sorted(directory.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names, modules = _check_spellings(tree)
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _builds_check(node, names, modules)):
                continue
            name = next((k.value for k in node.keywords if k.arg == "name"), None)
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                found.append(Construction(path.name, node.lineno, name.value))
                continue
            owner: ast.AST | None = node
            while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = parents.get(owner)
            found.append(Construction(path.name, node.lineno, owner.name if owner is not None else "<module>"))
    return sorted(found, key=lambda c: (c.file, c.line))


def covered_checks() -> set[str]:
    return {c for e in ENTRIES for c in e.checks} | set(NOT_A_COMPARISON)

