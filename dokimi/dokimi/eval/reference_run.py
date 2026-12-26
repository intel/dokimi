# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval score reference``: grade an answers or arms file with its questions' ``grading`` checks.

The answers come from the usual answer track (``answers generate``, ``arms run``) or from a
native tool's log (:mod:`dokimi.task_formats.imports.native_logs`); the checks are
:mod:`dokimi.eval.reference_checks`. The result is the artifact the judge would have written,
so reports, gates and model comparisons read it unchanged:

- a binary answers file (``with_docs``/``without_docs``) gives an ``eval.v1`` artifact whose
  condition blocks hold ``aggregate`` (0-100, the weighted share of checks passed), ``passed``
  and the per-check results;
- an ``arms.v1`` file gives the same file back with ``evaluations`` (``scores`` per arm).
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence

from dokimi.caching import is_empty_reply
from dokimi.eval.ask_outcome import ASK, outcome_of, require_judgeable_outcome
from dokimi.eval.call_counts import Calls
from dokimi.eval.leakgate import item_digests
from dokimi.eval.reference_checks import JUDGED, Ask, Grade, grade, validate_grading
from dokimi.records import NO_RETRIEVAL_SOURCES, Answer, Record, Run, read

SCORER = "reference"


@dataclass
class ConditionTally:
    """Counts for one condition. An errored grade (the answer call or a judge call failed) is ``errors``, apart from
    ``unscored`` (no check could score it, e.g. no judge): neither enters ``n``, the pass rate or the mean."""

    n: int = 0
    passed: int = 0
    unscored: int = 0
    errors: int = 0
    judge_unscored: int = 0
    check_unscored: int = 0
    score_sum: float = 0.0

    def add(self, g: Grade) -> None:
        score = g.score
        if score is None:
            if g.error is not None:
                self.errors += 1
            else:
                self.unscored += 1
            return
        self.n += 1
        self.score_sum += score
        self.passed += bool(g.passed)
        # Counted on the checks that ran: a pass here may not include the judged or the timed-out checks.
        self.judge_unscored += bool(g.unjudged)
        self.check_unscored += bool(g.unrun)

    def as_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "unscored": self.unscored,
            "errors": self.errors,
            "judge_unscored": self.judge_unscored,
            "check_unscored": self.check_unscored,
            "pass_rate": round(self.passed / self.n, 4) if self.n else None,
            "mean_score": round(self.score_sum / self.n, 4) if self.n else None,
        }


@dataclass
class ReferenceRun:
    run: Run
    evaluations: list[dict[str, Any]]
    tally: dict[str, ConditionTally] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    calls: Calls = field(default_factory=Calls)  # the judged checks whose call failed, and those it answered; not in the artifact


def _judge_checks(grades: Sequence[Mapping[str, Grade]]) -> Calls:
    """A judged check with an error lost its call; one with no detail ran (a failed or skipped one has a detail)."""
    checks = [c for per_condition in grades for g in per_condition.values() for c in g.checks if c.type in JUDGED]
    lost = sum(c.error is not None for c in checks)
    return Calls(lost, sum(not c.detail for c in checks))


def grading_by_id(questions: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Each question's ``grading`` block by id; refuses a set where a block cannot be graded."""
    out: dict[str, Mapping[str, Any]] = {}
    problems: list[str] = []
    for q in questions:
        if "grading" not in q:
            continue
        qid = str(q.get("id"))
        found = validate_grading(q["grading"])
        problems.extend(f"{qid}: {p}" for p in found)
        out[qid] = q["grading"]
    if problems:
        raise ValueError("questions with a grading block that cannot be graded: " + "; ".join(problems[:10]))
    return out


def _answer_state(answer: Answer) -> tuple[Optional[str], Optional[str]]:
    """The text to grade, and why there is none when it is an error.

    An errored answer, and an empty one (no content, or only whitespace), has no answer to
    grade: it is an error, never graded as "" (a negated check would pass it). A no-retrieval
    placeholder ("[FALLBACK: ...]") is not the model's answer either, but it is unscored, not an error.
    """
    if answer.doc_source in NO_RETRIEVAL_SOURCES and not answer.error:
        return None, None
    if answer.error:
        return None, str(answer.error)
    if is_empty_reply(answer.text):
        return None, "empty_reply"
    return answer.text, None


def _grade_record(rec: Record, grading: Mapping[str, Any], ask: Optional[Ask]) -> dict[str, Grade]:
    out: dict[str, Grade] = {}
    for name, answer in rec.answers.items():
        text, error = _answer_state(answer)
        out[name] = grade(grading, rec.question_text, text, ask, answer_error=error)
    return out


def any_graded(data: Any, questions: list[Mapping[str, Any]], *, source: str = "<answers>") -> bool:
    """Whether :func:`score` would grade a record of ``data``: one whose question has a grading block. No call."""
    return bool(_graded(data, questions, source)[2])


def _graded(data: Any, questions: list[Mapping[str, Any]], source: str) -> tuple[Run, dict[str, Any], list[Record]]:
    """The records of ``data``, the grading blocks by question id, and the records that have one."""
    run = read(data, source=source, section="answers" if isinstance(data, Mapping) and "answers" in data else None)
    gradings = grading_by_id(questions)
    return run, gradings, [r for r in run if r.key in gradings]


def score(data: Any, questions: list[Mapping[str, Any]], *, ask: Optional[Ask] = None,
          source: str = "<answers>", concurrency: int = 4) -> ReferenceRun:
    """Grade every answer in ``data`` (an answers or arms payload)."""
    run, gradings, graded = _graded(data, questions, source)
    missing = [r.key for r in run if r.key not in gradings]
    # Refused before any judge call: the checklist judge has no rubric for a clarifying question.
    # An ask set on either the answers record or its question counts.
    asks = {str(q.get("id")) for q in questions if outcome_of(q) == ASK}
    require_judgeable_outcome([{**r.raw, "expected_outcome": ASK} if r.key in asks else r.raw for r in graded],
                              "eval score reference")

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        grades = list(pool.map(lambda r: _grade_record(r, gradings[r.key], ask), graded))

    out = ReferenceRun(run=run, evaluations=[], missing=missing, calls=_judge_checks(grades))
    for rec, per_condition in zip(graded, grades, strict=True):
        blocks = {}
        for name, g in per_condition.items():
            out.tally.setdefault(name, ConditionTally()).add(g)
            blocks[name] = {**g.as_dict(), "scorer": SCORER}
        out.evaluations.append(_evaluation(run, rec, blocks))
    return out


def _evaluation(run: Run, rec: Record, blocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    ev: dict[str, Any] = {"question_id": rec.question_id, "question_text": rec.question_text}
    if run.shape == "arms":
        ev["scores"] = blocks
        return ev
    for name in ("with_docs", "without_docs"):
        ev[name] = blocks.get(name)
    with_docs, without = (blocks.get(n, {}).get("aggregate") for n in ("with_docs", "without_docs"))
    ev["delta"] = round(with_docs - without, 1) if with_docs is not None and without is not None else None
    return ev


def questions_digest(questions: Sequence[Mapping[str, Any]]) -> str:
    """SHA-256 of each question id with its ``grading`` digest (:func:`dokimi.eval.leakgate.item_digest`), in id
    order: the grading a reference scoring read. An edited check or expected answer changes it; key order does not."""
    pairs = sorted(item_digests(questions).items())
    return hashlib.sha256(json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")).hexdigest()


def artifact(result: ReferenceRun, data: Any, *, judge_model: Optional[str], judge_provider: Optional[str],
             questions_path: str, questions_sha256: Optional[str] = None) -> tuple[str, dict[str, Any]]:
    """``(kind, payload)`` to save: ``eval`` for a binary run, ``arms`` for an arms run. ``questions_sha256``
    (:func:`questions_digest`) lets ``eval headroom`` tell an edited questions file at the same path (#356)."""
    meta: dict[str, Any] = {
        "scorer": SCORER,
        "questions": questions_path,
        "summary": {name: t.as_dict() for name, t in result.tally.items()},
        "ungraded_questions": len(result.missing),
    }
    if questions_sha256 is not None:
        meta["questions_sha256"] = questions_sha256
    if isinstance(data, dict) and data.get("run_intent"):
        meta["run_intent"] = data["run_intent"]  # the intent the answers file was stamped with
    if isinstance(data, dict) and data.get("terminated"):
        meta["terminated"] = data["terminated"]  # the answers run stopped early: the eval covers part of it
    judge = {"judge_model": judge_model, "judge_provider": judge_provider}
    if result.run.shape == "arms":
        # arms.v1 requires judge strings next to `evaluations`; with no judge, the scorer is the stamp.
        judge = {k: v or SCORER for k, v in judge.items()}
        base = dict(data) if isinstance(data, Mapping) else {"answers": data}
        return "arms", {**base, **judge, "evaluations": result.evaluations, "reference_scoring": meta}
    return "eval", {
        "evaluated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **judge,
        "total_evaluations": len(result.evaluations),
        "evaluations": result.evaluations,
        "run_metadata": meta,
    }
