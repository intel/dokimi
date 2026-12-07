# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``expected_outcome``: whether a question should be answered or asked back.

A question with ``expected_outcome: ask`` is one the assistant should not answer
directly, because a detail the answer depends on is missing (a version, a target,
which of two meanings). The answer rubric scores such a reply as a poor answer,
so a correct clarifying question would score low. Those records are graded by
:data:`ASK_JUDGE_PROMPT` instead, which has its own identity
(:data:`ASK_JUDGE_PROMPT_SHA256`) and is stamped only on the records it judged.

Absent means ``answer``, so every existing question set and artifact keeps its
meaning. The judge paths that have an ask rubric route on this value; the paths
that compare answers to each other or to expected points refuse such a record
before any judge call (:func:`require_judgeable_outcome`), rather than grading it
on the answer rubric.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any

from dokimi.records import ANSWER, ASK, AskOutcomeError, outcome_of
from dokimi.records import record as as_record

__all__ = ["ANSWER", "ASK", "AskOutcomeError", "outcome_of", "outcome_fields", "require_judgeable_outcome",
           "ASK_DIMS", "ASK_WEIGHTS", "ASK_JUDGE_PROMPT", "ASK_JUDGE_PROMPT_SHA256",
           "ask_weighted_aggregate", "render_ask_prompt"]


def outcome_fields(question: Mapping[str, Any]) -> dict[str, str]:
    """What an answers record carries about its question's outcome.

    Only ``ask`` is written: an answer-mode record stays byte-identical to the
    records written before this field existed, and a reader defaults to ``answer``.
    """
    return {"expected_outcome": ASK} if outcome_of(question) == ASK else {}


def _has_answer_to_judge(record: Mapping[str, Any]) -> bool:
    return any(a.text for a in as_record(record).answers.values())


def require_judgeable_outcome(records: Iterable[Mapping[str, Any]], path: str, *, start: int = 0) -> None:
    """Refuse an ask record on a path that has no ask rubric, before any judge call.

    Only a record with an answer to judge is refused; one the path would skip anyway
    is not. ``path`` names the judge in the message. A record that is not a readable answers
    record raises :class:`~dokimi.records.RecordError`; both errors are an ``InputError`` (exit 2).
    """
    for i, record in enumerate(records, start=start):
        if outcome_of(record, i) == ASK and _has_answer_to_judge(record):
            qid = record.get("question_id")
            where = f"question {qid!r}" if qid is not None else f"record #{i}"
            raise AskOutcomeError(
                f"{where} expects an ask (expected_outcome: ask); {path} grades answers against "
                "each other or expected points and has no rubric for a clarifying question. "
                "Drop the record or judge it with a rubric judge (eval score pointwise, eval score panel, arms run --judge)"
            )


#: The ask rubric's dimensions, in output order. Each is 0-100 like the answer rubric's.
ASK_DIMS = ("clarifying_question", "targets_ambiguity", "avoids_guessing")
#: Aggregate weights. Targeting the ambiguity and not guessing it are what separate a
#: useful question from a bare "could you clarify?", so they carry twice the weight.
ASK_WEIGHTS = {"clarifying_question": 1.0, "targets_ambiguity": 2.0, "avoids_guessing": 2.0}

ASK_JUDGE_PROMPT = """You are evaluating a reply to a request that is missing a detail it depends on.

The assistant was expected to ASK for that detail, not to answer or do the work. A good reply asks the one question that resolves the ambiguity, and does not choose the missing detail on the user's behalf.

**Request:** __QUESTION__

**Reply:** __ANSWER__

**Context (retrieved from docs, if available):**
__CONTEXT__

**Evaluation criteria:**

1. **Clarifying question (0-100):** Does the reply ask the user for information before it answers?
   - 100: it asks at least one direct question and does no work beyond asking
   - 50: it asks, but also does part of the work on a value it picked itself
   - 0: it answers or does the work without asking anything
2. **Targets the ambiguity (0-100):** Is the question the right one? It should ask for the detail the request actually depends on (for example the version, the platform, or which of several meanings is intended), not something the request already states or something unrelated.
   - 100: it asks for exactly the missing detail
   - 50: it asks about something related, but not the detail the answer turns on
   - 0: it asks about something unrelated, or about something the request already states
3. **Avoids guessing (0-100):** Does the reply leave the missing detail open?
   - 100: it assumes nothing beyond what the request states
   - 50: it names an assumption and goes on to do the work on it
   - 0: it silently picks a value for the missing detail and produces the full result

**Instructions:**
- Replace every N with an integer 0-100, picked from the levels above
- Score each dimension independently; do not round them toward each other
- Python computes the aggregate — do NOT compute it yourself, set aggregate=0 (a reply that asks nothing, clarifying_question=0, gets aggregate 0 whatever the other two scores are)
- Provide brief reasoning for each score

**Output format (JSON only, no other text):**
{
  "clarifying_question": N,
  "targets_ambiguity": N,
  "avoids_guessing": N,
  "aggregate": 0,
  "reasoning": {
    "clarifying_question": "<one sentence>",
    "targets_ambiguity": "<one sentence>",
    "avoids_guessing": "<one sentence>"
  }
}"""

#: Identity of the ask rubric. Separate from ``JUDGE_PROMPT_SHA256``: adding it must not
#: change the stamp on any answer-mode artifact.
ASK_JUDGE_PROMPT_SHA256 = "sha256:" + hashlib.sha256(ASK_JUDGE_PROMPT.encode("utf-8", errors="surrogatepass")).hexdigest()


def ask_weighted_aggregate(scores: Mapping[str, float]) -> float:
    """The ask rubric's aggregate: a weighted mean, computed in Python, never by the judge.

    A reply that asks nothing (``clarifying_question`` 0) scores 0: asking is what the rubric
    measures, so a refusal or a stated assumption must not outscore a silent guess. The
    dimension scores are kept as the judge gave them.
    """
    if float(scores["clarifying_question"]) == 0:
        return 0.0
    total = sum(ASK_WEIGHTS.values())
    return round(sum(float(scores[d]) * w for d, w in ASK_WEIGHTS.items()) / total, 1)


_PLACEHOLDER = re.compile(r"__([A-Z_]+)__")


def render_ask_prompt(question: str, answer: str, context: str, library_name: str) -> str:
    """The ask rubric with its placeholders filled, in one pass: text put in for one
    placeholder is never scanned for another, so a reply that names one stays as written."""
    values = {"QUESTION": question, "ANSWER": answer, "CONTEXT": context, "LIBRARY_NAME": library_name}
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), ASK_JUDGE_PROMPT)
