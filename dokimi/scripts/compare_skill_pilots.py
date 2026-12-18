# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Compare two saved paired skill pilots offline. Write a Markdown report to stdout."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi import records
from dokimi.console import tolerate_console_encoding
from dokimi.eval.question_text import require_question_text
from dokimi.eval.reference_run import grading_by_id, questions_digest
from dokimi.files import InputError
from dokimi.questions.artifact import load_questions
from dokimi.report import fmt

SETTINGS = ("provider", "model", "judge_provider", "judge_model", "run_config")
UNRESOLVED = {"Disputed", "Unmeasured"}


@dataclass(frozen=True)
class Pilot:
    path: Path
    cases: dict[str, dict[str, Any]]
    run: records.Run
    by_id: dict[str, records.Record]

    @property
    def candidate(self) -> str:
        return self.run.treatments[0]


def _load(path: Path) -> Pilot:
    questions = load_questions(path / "questions.json").questions
    grades = grading_by_id(list(questions))
    cases = {str(q["id"]): q for q in questions}
    if not cases or grades.keys() != cases.keys():
        raise InputError(f"{path}: expected questions with grading checks")
    scored = path / "reference-scored.arms.v1.json"
    run = records.load(scored if scored.is_file() else path / "arms/arms.v1.json")
    if run.baseline != "baseline" or len(run.treatments) != 1 or not run.treatments[0].startswith("skill:"):
        raise InputError(f"{path}: expected one baseline and one skill arm")
    reference = run.meta.get("reference_scoring")
    digest = reference.get("questions_sha256") if isinstance(reference, Mapping) else None
    if digest is not None and digest != questions_digest(questions):
        raise InputError(f"{path}: question snapshot differs from the reference scoring inputs")
    by_id = {r.key: r for r in run}
    for qid, record in by_id.items():
        if qid not in cases or record.question_text != require_question_text(cases[qid]):
            raise InputError(f"{path}: saved answer prompt differs from the question snapshot for {qid!r}")
    return Pilot(path, cases, run, by_id)


def _validate(older: Pilot, revised: Pilot) -> list[str]:
    if older.candidate != revised.candidate:
        raise InputError("the pilot skill names differ. Compare revisions of the same skill.")
    if older.cases.keys() != revised.cases.keys():
        raise InputError("the pilot question IDs differ")
    for qid, left in older.cases.items():
        right = revised.cases[qid]
        if (require_question_text(left), left.get("prompt_style")) != (
            require_question_text(right), right.get("prompt_style")
        ):
            raise InputError(f"case {qid!r}: prompt or prompt style differs")
        if left["grading"] != right["grading"]:
            raise InputError(f"case {qid!r}: grading checks differ")

    unknown = []
    for field in SETTINGS:
        left_value, right_value = older.run.meta.get(field), revised.run.meta.get(field)
        if left_value is None or right_value is None:
            unknown.append(field)
        elif left_value != right_value:
            raise InputError(f"recorded {field} differs between the pilots")
    return unknown


def _status(pilot: Pilot, qid: str, arm: str, index: int) -> str:
    record = pilot.by_id.get(qid)
    if record is None or record.error:
        return "Unmeasured"
    answer, score = record.answers.get(arm), record.scores.get(arm)
    if not answer or not answer.text or answer.error or answer.raw.get("truncated") or not score or score.error:
        return "Unmeasured"
    checks = score.raw.get("checks", [])
    if not isinstance(checks, list) or index >= len(checks) or not isinstance(checks[index], Mapping):
        return "Unmeasured"
    check = checks[index]
    if check.get("score") == 0.5:
        return "Disputed"
    if check.get("passed") is True:
        return "Pass"
    if check.get("passed") is False:
        return "Fail"
    return "Unmeasured"


def _change(old: str, new: str) -> str:
    if {old, new} & UNRESOLVED:
        return "Unresolved"
    if old != new:
        return "Gain" if new == "Pass" else "Regression"
    return "Kept passing" if new == "Pass" else "Still failing"


def _next_step(unknown: list[str], baseline_drift: bool, changes: set[str]) -> str:
    if unknown or baseline_drift or "Unresolved" in changes:
        return "Review unresolved evidence, settings or changes in the baseline before deciding. Repeat matched pilots if needed."
    if changes & {"Regression", "Still failing"}:
        return "Read the failed answers, judge details and controls. Decide which failures need a focused edit or another run."
    return "Review the paired answers and passing controls. If they meet the release criteria, freeze the revision for a fresh holdout."


def _report(older: Pilot, revised: Pilot) -> str:
    unknown = _validate(older, revised)
    lines = [
        "# Skill pilot comparison", "",
        f"- Earlier pilot {fmt.code_cell(older.path)}",
        f"- Revised pilot {fmt.code_cell(revised.path)}",
        "",
        "Candidate changes compare the two skill arms directly. Baseline drift means a check changed verdict "
        "between the two no-skill answers. Sampling, cache replay and judge variation can affect these observations.",
    ]
    if unknown:
        lines += ["", "Settings unavailable for one or both pilots — " + ", ".join(unknown) + ". Confirm them before using the comparison to decide."]
    baseline_drift = False
    changes: set[str] = set()
    for qid, question in older.cases.items():
        lines += [
            "", f"## Case {fmt.code_cell(qid)}", "",
            "| Check | Earlier baseline | Revised baseline | Baseline comparison | Earlier skill | Revised skill | Skill comparison |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for index, _ in enumerate(question["grading"]["checks"]):
            left, right = (_status(p, qid, "baseline", index) for p in (older, revised))
            old, new = (_status(p, qid, p.candidate, index) for p in (older, revised))
            drift = _change(left, right)
            change = _change(old, new)
            baseline_drift |= drift in {"Gain", "Regression"}
            changes.update({drift, change} & {"Unresolved"})
            changes.add(change)
            baseline = "Drift" if drift in {"Gain", "Regression"} else drift
            lines.append(f"| {index + 1} | {left} | {right} | {baseline} | {old} | {new} | {change} |")
    lines += [
        "", "## Next decision", "",
        _next_step(unknown, baseline_drift, changes),
        "",
        "Check numbers follow the order in `questions.json` and each pilot's `pilot.md`.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("earlier_run", type=Path)
    parser.add_argument("revised_run", type=Path)
    args = parser.parse_args(argv)
    tolerate_console_encoding()
    try:
        print(_report(_load(args.earlier_run), _load(args.revised_run)))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
