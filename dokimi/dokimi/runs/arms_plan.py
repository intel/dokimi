# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``plan.v1`` of an arms run and the ``result.v1`` status of each of its cells (#94 R2, R-3).

A cell is one arm over the run's questions: arm ``<arm>`` for ``arms run`` (one per rep with
``--reps``), ``<matrix cell>/<arm>`` for ``arms matrix-run`` and ``subjects run``; its task is the
product. An arm has no verdict of its own, so a cell whose arm answered a question is
``inconclusive``. Layout: ``docs/run-directories.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.files import InputError
from dokimi.runner.plan import cell_id

if TYPE_CHECKING:
    from dokimi.eval.cells import MatrixCellDescriptor
    from dokimi.runs.rundir import RunDir

#: An arm has no verdict of its own: the run compares the arms.
NO_VERDICT = "an arm has no verdict of its own; the run compares the arms"


def arms_cell(arm: str, model: str | None, task: str, rep: int = 1) -> dict[str, Any]:
    """One planned cell, with its id."""
    return {"cell_id": cell_id(arm, model, task, rep), "arm": arm, "model": model, "task": task, "rep": rep}


def matrix_cell(cell: MatrixCellDescriptor, arm: str, product: str) -> dict[str, Any]:
    """The planned cell of ``arm`` in matrix cell ``cell`` over ``product``'s questions."""
    return arms_cell(f"{cell.name}/{arm}", cell.model, product)


def matrix_subjects(cells: list[MatrixCellDescriptor]) -> list[dict[str, Any]]:
    """Each matrix cell as a subject of the plan, pinned by what it runs under beyond its arms (provider,
    model, harness, plugins): a cell id names only the cell, so a changed cell changes the plan's digest here."""
    from dokimi.subjects.scorecard import _digest_values

    return [{"id": f"matrix cell {cell.name}", "kind": "matrix_cell", "sha": None,
             "fingerprint": _digest_values((cell.provider, cell.model, cell.harness, *cell.plugin_specs))}
            for cell in cells]


def answerer_subject(provider: str, model: str | None, harness: str, plugins: str) -> dict[str, Any]:
    """What an ``arms run`` answers under beyond its arms (provider, model, harness, plugins) as a subject of
    the plan: a plugin keeps the arm's name and a cell id names no provider, so a change shows in the digest here."""
    from dokimi.subjects.scorecard import _digest_values

    specs = [spec.strip() for spec in plugins.split(",") if spec.strip()]
    return {"id": "answerer", "kind": "answerer", "sha": None,
            "fingerprint": _digest_values((provider, model or "", harness, *specs))}


def arms_plan(*, specs: list[str], questions: str, product: str, cells: list[dict[str, Any]],
              harnesses: list[str], judge: str | None) -> dict[str, Any]:
    """The plan of an arms run: each arm spec is a subject, pinned by the content it reads, and the
    question file is the suite. ``judge`` is the grader's id (``provider/model``), None for an unjudged run."""
    from dokimi.subjects.scorecard import _digest_arm_spec, _digest_values

    return {
        "subjects": [{"id": spec, "kind": "arm", "sha": None, "fingerprint": _digest_arm_spec(spec, base=Path.cwd())}
                     for spec in specs],
        "suites": [{"id": product, "hash": str(_digest_values((questions,))), "reasons": ["--questions"]}],
        "models": list(dict.fromkeys(c["model"] for c in cells)),
        "harnesses": list(dict.fromkeys(harnesses)),
        "grader": {"id": f"judge:{judge}" if judge else "unjudged", "digest": None},
        "varied_variable": "context",
        "cells": cells,
        "budget": {"cells": len(cells)},
    }


def record_arms(run: RunDir, data: dict[str, Any], source: str, cells: dict[str, str], *,
                no_verdict: str = NO_VERDICT) -> None:
    """Give each arm's cell (``cells``: arm name -> cell id) the status its ``arms.v1`` output ``data``
    shows: ``inconclusive`` (measured, no verdict) when the arm answered a question, ``infra_error`` when it
    answered none or the run stopped on a run-wide failure (``terminated``)."""
    from dokimi.records import read

    answers = list(read(data, source=source, section="answers"))
    stopped = data.get("terminated")
    for arm, cid in cells.items():
        answered = sum(1 for rec in answers if (a := rec.answer(arm)) is not None and a.text and not a.error)
        status = "inconclusive" if answered and not stopped else "infra_error"
        total = stopped.get("questions_requested", len(answers)) if stopped else len(answers)  # rows so far on a stop
        detail = f"{answered} of {total} questions answered; " + (
            f"the cell stopped: {stopped.get('reason')}" if stopped else no_verdict)
        run.record_cell(cid, status, model=data.get("model"), detail=detail)


def record_matrix(run: RunDir, product: str, cells: list[MatrixCellDescriptor], arms: list[str],
                  saved: dict[str, Path], *, no_verdict: str = NO_VERDICT) -> None:
    """Give each matrix cell's arms the status of the ``arms.v1`` file it saved (``saved``, by matrix cell
    name), as :func:`record_arms`; a matrix cell with no file stays ``not_run``."""
    for cell in cells:
        path = saved.get(cell.name)
        if path is not None:
            record_arms(run, _read_arms(path), str(path),
                        {arm: matrix_cell(cell, arm, product)["cell_id"] for arm in arms}, no_verdict=no_verdict)


def _read_arms(path: Path) -> dict[str, Any]:
    """The ``arms.v1`` object a matrix cell saved at ``path``, or :class:`InputError` naming it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise InputError(f"{path} is not UTF-8 text: {exc}") from exc
    except OSError as exc:  # unreadable, as the TOML descriptor is named
        reason = getattr(exc, "strerror", None) or exc
        raise InputError(f"cannot read {path}: {reason}") from exc
    except RecursionError as exc:  # nested past the parser's limit: named; a malformed file keeps its error
        raise InputError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"{path}: expected a JSON object, got {type(data).__name__}")
    return data
