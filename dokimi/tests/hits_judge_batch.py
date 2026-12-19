# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A small batch of ``dokimi:review_replay`` cells for ``repo hits judge`` tests, graded by the real grader, and a
scripted judge whose reply names the label each finding's message asks for."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi import llm
from dokimi.metrics.usage import UsageRecord
from dokimi.repos.graders import main, review

TASK = "review_replay_pr42"
MODEL = "claude-sonnet-5-5"
JUDGE = "anthropic/claude-opus-5-5"
GOLD = [{"id": "t_loop", "file": "src/calc.py", "line": 10, "kind": "correctness", "comment": "the loop is off by one",
         "addressed": True},
        {"id": "t_op", "file": "src/calc.py", "line": 30, "kind": "correctness",
         "comment": "mul adds instead of multiplying", "addressed": True}]
AGENT = {"cost_usd": 0.1, "num_turns": 3, "timed_out": False, "is_error": False, "rc": 0, "over_budget": False,
         "network": "none"}
#: Two cells of two credited pairs each; a message names the judge's label.
CELLS = {"guidance:none": ["off by one: same point", "mul: related"],
         "guidance:raw": ["loop bound: same point", "operator: unrelated"]}


def cell_dir(batch: Path, arm: str) -> Path:
    return batch / f"{TASK}__{arm.replace(':', '-')}__{MODEL}__r1"


def answer(messages: list[str], rules: tuple[str, str] = ("", "")) -> str:
    findings = [{"file": "src/calc.py", "line": line, "severity": "minor", "rule": rule, "message": message}
                for line, message, rule in zip((10, 30), messages, rules, strict=True)]
    return "Review done.\n```json\n" + json.dumps(findings) + "\n```\n"


def put(batch: Path, arm: str, text: str) -> Path:
    """One replay cell of ``arm`` answering ``text``, graded against the task's gold file under ``_eval/content``."""
    task_dir = batch / "_eval" / "content" / "tasks" / TASK
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "gold.json").write_text(json.dumps(GOLD))
    spec = {"id": TASK, "family": "review", "grader": "dokimi:review_replay", "score": {"metric": "recall", "max": 1}}
    (task_dir / "task.json").write_text(json.dumps(spec))
    metrics, details = main.split_result(review.grade_replay(spec, task_dir, text))
    rd = cell_dir(batch, arm)
    rd.mkdir(parents=True, exist_ok=True)
    grade = {"status": "graded", "pass": None, "success": None, "score": metrics["recall"], "score_only": True,
             "reasons": []}
    (rd / "result.json").write_text(json.dumps({"task": TASK, "arm": arm, "model": MODEL, "rep": 1, "score_task": True,
                                                "grade": grade, "score_max": 1.0, "harness_version": "1.0",
                                                "agent": AGENT}))
    (rd / "meta.json").write_text("{}")
    (rd / "task.json").write_text(json.dumps(spec))
    (rd / "answer.txt").write_text(text)
    (rd / "grade.json").write_text(json.dumps({"schema": "repo_grade.v1", "grader": "dokimi:review_replay",
                                               "pass": None, "metrics": metrics, "details": details, "errors": []}))
    return rd


def batch(tmp: Path) -> Path:
    out = tmp / "replay"
    for arm, messages in CELLS.items():
        put(out, arm, answer(messages))
    return out


def reply(request) -> str:
    """The label after the colon of the finding's message in the prompt."""
    prompt = llm.prompt_text(request)
    label = next(m.split(": ")[1] for ms in CELLS.values() for m in ms if f'"text": "{m}' in prompt)
    return json.dumps({"label": label, "reason": f"the judge read {label}"})


def judge(cost_usd: float | None = 0.4) -> llm.FakeAdapter:
    """The scripted judge, each live call priced ``cost_usd`` (``None``: no known price)."""
    return llm.FakeAdapter(respond=reply, usage=UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15,
                                                            cost_usd=cost_usd))
