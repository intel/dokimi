# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""More rows of the exit-code table, for the capped leaves that have none of the rows of exit_table_rows.py.

These rows run the scenarios that need no cap (S0, S3 to S5, S7): the doc gives the generic codes of its row 0 and
row 1 for them, and a cap scenario of a command whose cap is checked on an estimate decides nothing yet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from dokimi import llm
from dokimi.defaults import DEFAULT_GENERATOR_MODEL
from tests.exit_table_rows import (KIND_SCENARIOS, Q0, Q_ROW1, Q_ROW1_CRASH, Argv, Codes, Command, Quote, _cap,
                                   _novelty_base, _pick_base, _skill_dir, _skill_file)


def _generic_cells() -> dict[str, tuple[Codes, Quote]]:
    return {"S0": (0, Q0), "S3": (1, Q_ROW1), "S4": (1, Q_ROW1), "S5": (0, Q0), "S7": ((1, 5), Q_ROW1_CRASH)}


def _graph_argv(tmp: Path, cap: float) -> list[str]:
    skill = _skill_file(tmp)
    return ["eval", "graph", str(skill), "--extract-model", "openai/extractor-m", "--out", str(tmp / "graph.json"),
            *_cap(cap)]


def _sensitivity_argv(tmp: Path, cap: float) -> list[str]:
    queries = tmp / "q.json"
    queries.write_text(json.dumps(["profile a binary", "tune a slow query"]), encoding="utf-8")
    a = _skill_dir(tmp, "a", "profile a binary with perf")
    b = _skill_dir(tmp, "b", "tune a database")
    return ["skill", "sensitivity", str(a), "--competitors", f"skill:{b}", "--queries", str(queries), "--model", "m",
            "--reps", "1", "--out", str(tmp / "sensitivity.json"), *_cap(cap)]


def _triggers_argv(tmp: Path, cap: float) -> list[str]:
    root = tmp / "skills"
    for name in ("alpha", "beta"):
        _skill_dir(root, name, f"Does {name} things.")
    questions = tmp / "questions.json"
    items = ["How do I pin the thread count?", "Why does parallel_for hang?", "Explain task_arena reuse"]
    questions.write_text(json.dumps([{"id": f"q{i}", "question": q} for i, q in enumerate(items, 1)]),
                         encoding="utf-8")
    return ["eval", "triggers", "generate", "--catalog", str(root), "--questions", f"{questions}=none", "--rewrite",
            "--model", f"openai/{DEFAULT_GENERATOR_MODEL}", "--out", str(tmp / "set.json"), *_cap(cap)]


def _catalog_novelty_argv(tmp: Path, cap: float) -> list[str]:
    _skill_file(tmp / "catalog")
    return ["catalog", "novelty", str(tmp / "catalog"), "--out-dir", str(tmp / "out"), "--model", "answerer-m",
            "--judge-model", "judge-m", "--concurrency", "1", *_cap(cap)]


def _rewrite_base(_request: llm.Request) -> str:
    return "Please help me with the thing."


def _row(name: str, argv: Argv, base: Callable[[llm.Request], Any], target: int = 2,
         cells: dict[str, tuple[Codes, Quote]] | None = None) -> Command:
    return Command(name, argv, base, cells or _generic_cells(), only=KIND_SCENARIOS, target=target, group="reach")


MORE = [
    _row("eval graph", _graph_argv, _novelty_base, target=1),
    _row("skill sensitivity", _sensitivity_argv, _pick_base, cells={**_generic_cells(), "S7": (1, Q_ROW1)}),
    _row("eval triggers generate", _triggers_argv, _rewrite_base),
    _row("catalog novelty", _catalog_novelty_argv, _novelty_base, cells={**_generic_cells(), "S7": (1, Q_ROW1)}),
]
#: These rows are named for the leaf they drive.
LEAF_OF_MORE = {c.name: c.name for c in MORE}
