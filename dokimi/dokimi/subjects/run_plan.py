# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``plan.v1`` of a ``subjects run`` and the ``result.v1`` status of each of its cells (#94 R2, R-4).

A cell is one awareness arm of one matrix cell over one product's questions (arm
``<matrix cell>/<arm>``, task the product), and, when the run executes ``suite.tasks``, one work
harness on one task and rep (arm ``work/<harness>``). Layout: ``docs/run-directories.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.runner.plan import cell_id

from .models import SubjectDescriptor
from .scorecard import _digest_ref, _digest_values

if TYPE_CHECKING:
    from dokimi.eval.cells import MatrixCellDescriptor
    from dokimi.runs.rundir import RunDir

#: An awareness arm has no verdict of its own: the scorecard compares the arms.
NO_VERDICT = "subjects run gives an awareness arm no verdict; the scorecard compares the arms"


@dataclass(frozen=True)
class Work:
    """The ``suite.tasks`` part of a run that executes them."""

    harnesses: list[str]
    model: str | None
    tasks: list[str]
    repeats: int


def _awareness_cell(matrix_cell: MatrixCellDescriptor, arm: str, product: str) -> dict[str, Any]:
    arm_id = f"{matrix_cell.name}/{arm}"
    return {"cell_id": cell_id(arm_id, matrix_cell.model, product, 1), "arm": arm_id,
            "model": matrix_cell.model, "task": product, "rep": 1}


def _work_cell(harness: str, model: str | None, task: str, rep: int) -> dict[str, Any]:
    arm_id = f"work/{harness}"
    return {"cell_id": cell_id(arm_id, model, task, rep), "arm": arm_id, "model": model, "task": task, "rep": rep}


def subject_plan(descriptor: SubjectDescriptor, *, questions: list[str], cells: list[MatrixCellDescriptor],
                 arms: list[str], judge: str | None, work: Work | None) -> dict[str, Any]:
    """The plan of a run: every product x matrix cell x awareness arm, then every work harness x
    task x rep. ``questions`` is each product's question file, ``arms`` the arms' runtime names,
    ``judge`` the judge as ``provider/model`` when the run is judged."""
    planned = [_awareness_cell(cell, arm, product) for product in descriptor.suite.products
               for cell in cells for arm in arms]
    suites = [{"id": product, "hash": str(_digest_values((path,))), "reasons": ["suite.products"]}
              for product, path in zip(descriptor.suite.products, questions, strict=True)]
    models: list[str | None] = [cell.model for cell in cells]
    harnesses = [cell.harness for cell in cells]
    graders = [f"judge:{judge}" if judge else "unjudged"]
    if work is not None:
        planned += [_work_cell(harness, work.model, task, rep) for harness in work.harnesses
                    for task in work.tasks for rep in range(1, work.repeats + 1)]
        suites.append({"id": "suite.tasks", "hash": str(_digest_values(descriptor.suite.tasks)),
                       "reasons": ["suite.tasks, run with --work-harnesses"]})
        models.append(work.model)
        harnesses += work.harnesses
        graders.append("task-verifier")
    subject = descriptor.subject
    return {
        "subjects": [{"id": subject.id, "kind": subject.kind, "sha": None,
                      "fingerprint": _digest_ref(subject.ref, base=Path.cwd())}],
        "suites": suites,
        "models": list(dict.fromkeys(models)),
        "harnesses": list(dict.fromkeys(harnesses)),
        "grader": {"id": "+".join(graders), "digest": None},
        "varied_variable": "context",
        "cells": planned,
        "budget": {"cells": len(planned)},
    }


def record_awareness(run: RunDir, product: str, cells: list[MatrixCellDescriptor], arms: list[str],
                     rollup: dict[str, Any]) -> None:
    """Give each awareness cell of ``product`` the status its matrix cell's ``arms.v1`` file shows:
    ``inconclusive`` (measured, no verdict) when the arm answered a question, ``infra_error`` when
    it answered none. A matrix cell the rollup does not name stays ``not_run``."""
    from dokimi.records import load

    ran = {row.get("matrix_cell"): row for row in rollup.get("cells", [])}
    for cell in cells:
        row = ran.get(cell.name)
        if row is None:
            continue
        answers = list(load(row["artifact"], section="answers"))
        for arm in arms:
            answered = sum(1 for rec in answers if (a := rec.answer(arm)) is not None and a.text and not a.error)
            status = "inconclusive" if answered else "infra_error"
            run.record_cell(_awareness_cell(cell, arm, product)["cell_id"], status, model=row.get("model"),
                            detail=f"{answered} of {len(answers)} questions answered; {NO_VERDICT}")


def record_work(run: RunDir, task_runs: dict[str, Any], model: str | None, *, dry_run: bool) -> None:
    """Give each work cell the verdict of its ``task_runs.v1`` row: ``pass`` or ``fail``,
    ``infra_error`` for a row with no verdict (the harness raised, the solver made no attempt),
    ``not_run`` for a dry run's."""
    from dokimi.harnesses.runner import is_errored

    for row in task_runs.get("results", []):
        cid = _work_cell(row["harness"], model, row["task"], row.get("repeat", 1))["cell_id"]
        if dry_run:
            run.record_cell(cid, "not_run", detail="--work-dry-run: no agent ran")
        elif is_errored(row):
            metrics = row.get("metrics", {})
            run.record_cell(cid, "infra_error", model=model,
                            detail=str(metrics.get("error") or metrics.get("solver_error")))
        else:
            run.record_cell(cid, "pass" if row.get("passed") else "fail", model=model)
