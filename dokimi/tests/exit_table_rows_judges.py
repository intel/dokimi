# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Rows of the exit-code table for the judge, question and coverage leaves that had none (#2065, #2036).

The cap of these leaves is checked once, on a list-price estimate, before the first call: a cap scenario or an
unpriced reply decides nothing for them, so a row runs the scenarios with no cap (S0, S3 to S5, S7), as the rows
of ``exit_table_rows_more.py`` do. ``eval skill-coverage`` also checks its cap before each call, so its row runs S1
too, with a cap its estimate passes and its first reply reaches (``caps``), and S6: its first call fails on every
attempt, which ends the run before any cap. It cannot run S2 and S8, which the doc does not decide for it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from dokimi import llm
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER
from tests.exit_table_rows import KIND_SCENARIOS, Q0, Q_ROW1, Q_ROW1_CRASH, Argv, Codes, Command, Quote, _cap

LIBRARY = "oneTBB"
JUDGE = f"{DEFAULT_JUDGE_PROVIDER}/{DEFAULT_JUDGE_MODEL}"
VALIDATE_BASES = 20
LONG = "Use parallel_for to split the loop across the worker threads, then join them. " * 30


def _docs_answers(tmp: Path) -> Path:
    """Answers in the `with_docs` / `without_docs` shape `eval score pointwise` reads."""
    path = tmp / "answers.json"
    rows = [{"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
             "with_docs": {"answer": LONG + str(i), "retrieved_docs": [{"snippet": "parallel_for"}]},
             "without_docs": {"answer": LONG + "no docs " + str(i)}} for i in range(2)]
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _arms_answers(tmp: Path, questions: int = 2) -> Path:
    """Answers in the `arms` shape the other judge leaves read: a baseline and a skill arm per question."""
    path = tmp / "arms.json"
    rows = [{"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
             "arms": {"baseline": {"answer": LONG + str(i)}, "skill": {"answer": LONG + "more " + str(i)}}}
            for i in range(questions)]
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _points(tmp: Path) -> Path:
    path = tmp / "q.json"
    path.write_text(json.dumps({"questions": [
        {"id": f"Q{i}", "text": f"How do I split loop {i}?", "expected_topics": ["parallel_for", "join the workers"]}
        for i in range(2)]}), encoding="utf-8")
    return path


def _pointwise_argv(tmp: Path, cap: float) -> list[str]:
    return ["eval", "score", "pointwise", "--product", LIBRARY, "--answers", str(_docs_answers(tmp)), "--judge", JUDGE,
            "--concurrency", "1", "--out", str(tmp / "eval.json"), *_cap(cap)]


def _pairwise_argv(tmp: Path, cap: float) -> list[str]:
    return ["eval", "score", "pairwise", "--answers", str(_arms_answers(tmp)), "--judge", JUDGE, "--concurrency", "1",
            "--out", str(tmp / "pairwise.json"), *_cap(cap)]


def _checklist_argv(tmp: Path, cap: float) -> list[str]:
    return ["eval", "score", "checklist", "--answers", str(_arms_answers(tmp)), "--questions", str(_points(tmp)),
            "--judge", JUDGE, "--concurrency", "1", "--out", str(tmp / "checklist.json"), *_cap(cap)]


def _validate_argv(tmp: Path, cap: float) -> list[str]:
    """20 bases and one degradation: a judge that tells the intact answer from the truncated one 20 times in 20 passes."""
    return ["eval", "judge", "validate", "--answers", str(_arms_answers(tmp, VALIDATE_BASES)), "--bases",
            str(VALIDATE_BASES), "--variants", "truncate_20", "--judge", JUDGE, "--concurrency", "1", "--out",
            str(tmp / "validity.json"), *_cap(cap)]


def _wording_argv(tmp: Path, cap: float) -> list[str]:
    return ["eval", "judge", "wording", "--answers", str(_arms_answers(tmp)), "--bases", "2", "--judge", JUDGE,
            "--concurrency", "1", "--out", str(tmp / "wording.json"), *_cap(cap)]


def _agreement_argv(tmp: Path, cap: float) -> list[str]:
    return ["eval", "judge", "agreement", "--answers", str(_arms_answers(tmp)), "--judge", JUDGE, "--judge",
            "anthropic/claude-haiku-5-5", "--concurrency", "1", "--out", str(tmp / "agreement.json"), *_cap(cap)]


def _refine_argv(tmp: Path, cap: float) -> list[str]:
    path = tmp / "questions.json"
    items = [{"id": f"q{i}", "question": f"How do I tune the {i}th loop?", "difficulty": level}
             for i, level in enumerate(("beginner", "intermediate", "advanced"), 1)]
    path.write_text(json.dumps({"questions": items}), encoding="utf-8")
    return ["eval", "questions", "refine", "--questions", str(path), "--product", LIBRARY, "--fill-gaps",
            "--fill-model", DEFAULT_GENERATOR_MODEL, "--fill-provider", "openai", "--out", str(tmp / "refined.json"),
            *_cap(cap)]


def _coverage_argv(tmp: Path, cap: float) -> list[str]:
    skill = tmp / "skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: perf\ndescription: Profile a slow binary.\n---\n\n# Perf\n\nAlways run perf record first.\n",
                     encoding="utf-8")
    evals = tmp / "evals.json"
    evals.write_text(json.dumps({"skill_name": "perf", "evals": [
        {"id": 1, "prompt": "profile ./a.out", "expected_output": "uses perf record"},
        {"id": 2, "prompt": "why is it slow", "expected_output": "reads the report"}]}), encoding="utf-8")
    return ["eval", "skill-coverage", str(skill), str(evals), "--model", JUDGE, "--out", str(tmp / "coverage.json"),
            *_cap(cap)]


_SCORES = {"correctness": 70, "completeness": 70, "specificity": 70, "code_quality": 70, "actionability": 70,
           "aggregate": 0}


def _scores_base(_request: llm.Request) -> str:
    return json.dumps(_SCORES)


def _discerning_base(request: llm.Request) -> str:
    """A judge that scores an intact answer (its last sentence is followed by the number the fixture ends with) 90 and a cut one 20."""
    intact = re.search(r"join them\. (more )?\d+", llm.prompt_text(request)) is not None
    return json.dumps({**_SCORES, **{key: 90 if intact else 20 for key in _SCORES if key != "aggregate"}})


def _pairwise_base(_request: llm.Request) -> str:
    return "A"


def _checklist_base(_request: llm.Request) -> str:
    return "YES"


def _refine_base(_request: llm.Request) -> str:
    return json.dumps([f"How do I debug a deadlock in case {i}?" for i in range(9)])


def _coverage_base(request: llm.Request) -> str:
    if '{"requirements"' in llm.prompt_text(request):
        return json.dumps({"requirements": [{"section": "must_hold", "text": "Run perf record first."}]})
    return json.dumps({"items": {"mh-01": ["1"]}})


Q_STRADDLE = Quote("3 | Inconclusive ... the result is undecided (`eval judge validate`: a pass whose interval straddles "
                   "the gate, or a variant no pair was built for, with `--strict` making it 1)",
                   "`eval judge validate`: a pass whose interval straddles the gate")
Q_EVERY_CALL = Quote("`eval judge agreement` with a repeated `--judge` and `eval score pairwise` exit 1, not 2, when "
                     "every judge call fails",
                     "`eval judge agreement` with a repeated `--judge` and `eval score pairwise` exit 1, not 2, when "
                     "every judge call fails")


Q_LOST = Quote("`eval score pointwise`, ... and `eval questions refine` exit 1 once they have saved their report and "
               "printed its \"saved\" line when a model call was lost and the run went on",
               "`eval score pointwise`, `eval score pairwise`, `eval score checklist`, `eval judge wording`, "
               "`eval judge agreement` and `eval questions refine` exit 1 once they have saved their report and printed "
               "its \"saved\" line when a model call was lost and the run went on")


def _cells(*, s3: tuple[Codes, Quote] = (1, Q_LOST), s4: tuple[Codes, Quote] = (1, Q_ROW1),
           s7: tuple[Codes, Quote] = (1, Q_LOST)) -> dict[str, tuple[Codes, Quote]]:
    """S0 and S5 are rows 0 of the table. A call lost while the run went on (S3: a permanent provider error, S7: an
    error of a type nobody expects that the command absorbs) is exit 1 once the report is saved: the sentence of the
    doc that names the leaves. Every call failing (S4) is a failed model call: exit 1."""
    return {"S0": (0, Q0), "S3": s3, "S4": s4, "S5": (0, Q0), "S7": s7}


Q_COVERAGE_CAP = Quote("`eval skill-coverage` exits 1 too, ... when `--max-usd` stops it mid-run, after its first call",
                       "`eval skill-coverage` exits 1 too, with the stop reason on stderr and no map written, when "
                       "`--max-usd` stops it mid-run, after its first call")


Q_COVERAGE_TRANSIENT = Quote("`eval skill-coverage` exits 1, ... when ... a transient one ... that ran out of retries, "
                             "stops its two calls",
                             "`eval skill-coverage` exits 1, with the stop reason on stderr and no map written",
                             "or a transient one (a rate limit, an outage, a timeout) that ran out of retries, stops its "
                             "two calls")


def _row(name: str, argv: Argv, base: Callable[[llm.Request], Any], cells: dict[str, tuple[Codes, Quote]],
         target: int = 2, only: tuple[str, ...] = KIND_SCENARIOS, caps: dict[str, float] | None = None) -> Command:
    return Command(name, argv, base, cells, only=only, target=target, group="judges", caps=caps or {})


JUDGES = [
    _row("eval score pointwise", _pointwise_argv, _scores_base, _cells()),
    _row("eval score pairwise", _pairwise_argv, _pairwise_base, _cells(s4=(1, Q_EVERY_CALL))),
    _row("eval score checklist", _checklist_argv, _checklist_base, _cells()),
    _row("eval judge validate", _validate_argv, _discerning_base,
         _cells(s3=(3, Q_STRADDLE), s7=(3, Q_STRADDLE))),
    _row("eval judge wording", _wording_argv, _scores_base, _cells()),
    _row("eval judge agreement", _agreement_argv, _scores_base, _cells(s4=(1, Q_EVERY_CALL))),
    _row("eval questions refine", _refine_argv, _refine_base, _cells()),
    _row("eval skill-coverage", _coverage_argv, _coverage_base,
         {**_cells(s3=(1, Q_ROW1), s7=((1, 5), Q_ROW1_CRASH)), "S1": (1, Q_COVERAGE_CAP),
          "S6": (1, Q_COVERAGE_TRANSIENT)}, target=1,
         only=("S1", "S6", *KIND_SCENARIOS), caps={"S1": 1.0}),
]
#: These rows are named for the leaf they drive.
LEAF_OF_JUDGES = {c.name: c.name for c in JUDGES}
