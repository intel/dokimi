# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``plan.v1`` of a ``subjects run`` and the ``result.v1`` status of each of its cells (#94 R2, R-4).

A cell is one awareness arm of one matrix cell over one product's questions (arm
``<matrix cell>/<arm>``, task the product), and, when the run executes ``suite.tasks``, one work
harness on one task and rep (arm ``work/<harness>``). Layout: ``docs/run-directories.md``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.runs.arms_plan import arms_cell, matrix_cell

from .models import SubjectArtifact, SubjectDescriptor
from .scorecard import _digest_ref, _digest_values, _field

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
    tasks: dict[str, Path]  # each task's name -> its directory
    repeats: int


def _work_cell(harness: str, model: str | None, task: str, rep: int) -> dict[str, Any]:
    return arms_cell(f"work/{harness}", model, task, rep)


def _tasks_digest(tasks: dict[str, Path]) -> str:
    """Of each task, its name and its directory's content (instruction, verifier, environment)."""
    h = hashlib.sha256()
    for name, path in tasks.items():
        h.update(_field(name))
        h.update(_field(str(_digest_ref(str(path), base=Path.cwd()))))
    return "sha256:" + h.hexdigest()


def _subject_fingerprint(subject: SubjectArtifact) -> str | None:
    """The digest of the subject's ref; a bundle's also covers each member's kind, ref and content,
    since a bundle may have no ref of its own."""
    if not subject.members:
        return _digest_ref(subject.ref, base=Path.cwd())
    h = hashlib.sha256()
    h.update(_field(str(_digest_ref(subject.ref, base=Path.cwd()))))
    for member in subject.members:
        for value in (member.kind, member.ref, str(_digest_ref(member.ref, base=Path.cwd()))):
            h.update(_field(value))
    return "sha256:" + h.hexdigest()


def subject_plan(descriptor: SubjectDescriptor, *, questions: list[str], cells: list[MatrixCellDescriptor],
                 arms: list[str], judge: str | None, work: Work | None) -> dict[str, Any]:
    """The plan of a run: every product x matrix cell x awareness arm, then every work harness x
    task x rep. ``questions`` is each product's question file, ``arms`` the arms' runtime names,
    ``judge`` the judge as ``provider/model`` when the run is judged."""
    planned = [matrix_cell(cell, arm, product) for product in descriptor.suite.products
               for cell in cells for arm in arms]
    suites = [{"id": product, "hash": str(_digest_values((path,))), "reasons": ["suite.products"]}
              for product, path in zip(descriptor.suite.products, questions, strict=True)]
    models: list[str | None] = [cell.model for cell in cells]
    harnesses = [cell.harness for cell in cells]
    graders = [f"judge:{judge}" if judge else "unjudged"]
    if work is not None:
        planned += [_work_cell(harness, work.model, task, rep) for harness in work.harnesses
                    for task in work.tasks for rep in range(1, work.repeats + 1)]
        suites.append({"id": "suite.tasks", "hash": _tasks_digest(work.tasks),
                       "reasons": ["suite.tasks, run with --work-harnesses"]})
        models.append(work.model)
        harnesses += work.harnesses
        graders.append("task-verifier")
    subject = descriptor.subject
    return {
        "subjects": [{"id": subject.id, "kind": subject.kind, "sha": None,
                      "fingerprint": _subject_fingerprint(subject)}],
        "suites": suites,
        "models": list(dict.fromkeys(models)),
        "harnesses": list(dict.fromkeys(harnesses)),
        "grader": {"id": "+".join(graders), "digest": None},
        "varied_variable": "context",
        "cells": planned,
        "budget": {"cells": len(planned)},
    }


def record_work(run: RunDir, row: dict[str, Any], model: str | None, *, dry_run: bool) -> None:
    """Give a work cell the verdict of its ``task_runs.v1`` row: ``pass`` or ``fail``,
    ``infra_error`` for a row with no verdict (the harness raised, the solver made no attempt),
    ``not_run`` for a dry run's."""
    from dokimi.harnesses.runner import is_errored

    cid = _work_cell(row["harness"], model, row["task"], row.get("repeat", 1))["cell_id"]
    if dry_run:
        run.record_cell(cid, "not_run", detail="--work-dry-run: no agent ran")
    elif is_errored(row):
        metrics = row.get("metrics", {})
        run.record_cell(cid, "infra_error", model=model,
                        detail=str(metrics.get("error") or metrics.get("solver_error")))
    else:
        run.record_cell(cid, "pass" if row.get("passed") else "fail", model=model)
