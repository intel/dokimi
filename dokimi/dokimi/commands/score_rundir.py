# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The run directory of ``eval score pointwise``, ``reference``, ``pairwise`` and ``checklist`` (#94 R2, R-6;
docs/run-directories.md).

Without ``--out``, the leaf runs in a run directory: ``--out-dir DIR``, else ``<runs root>/NAME`` with
``--name NAME``, else ``<runs root>/<run_id>``. Its plan has one cell, the scoring of the answers file by the
leaf's judge: ``inconclusive`` once the leaf's artifact is saved (scores, no verdict), ``infra_error`` when no
answer got a score. ``--out FILE`` writes that one file and no run directory, as before.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from dokimi import cli_flags
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.runs.rundir import RunDir

#: A score has no verdict of its own: a report or a comparison reads it.
NO_VERDICT = "a score has no verdict of its own"


def add_run_flags(parser: argparse.ArgumentParser, what: str) -> None:
    """``--name`` and ``--out-dir``, which name the run directory; ``what`` the leaf's files in it."""
    cli_flags.add(parser, "run_name", "--name", default=None, dest="run_id", metavar="NAME",
                  help="Run name: the run directory is <runs root>/NAME (docs/run-directories.md)")
    cli_flags.add(parser, "output", "--out-dir", default=None, dest="out_dir", metavar="DIR",
                  help=f"Run in this new run directory: run.json, plan.v1, result.v1 and {what} "
                       "(default: <runs root>/<run_id>; docs/run-directories.md)")


def refuse_run_flags(args: argparse.Namespace, what: str, *, out_in_a_run: bool = False) -> None:
    """``--out`` writes one ``what`` file and opens no run directory, so ``--name`` and ``--out-dir``, which name
    that directory, are refused with it; without ``--out`` the run directory is checked, as ``arms run`` checks it.
    Before any paid call (docs/run-directories.md).

    ``out_in_a_run``: also refuse an ``--out`` file in a run directory, where it could replace that run's files
    (``answers generate``). The ``eval score`` leaves keep their ``--out`` as it was: an arms file named
    ``run.json`` (docs/benchmarking-and-comparison.md) makes its directory look like a run's."""
    from dokimi.commands.arms_rundir import checked_home

    name, out_dir = getattr(args, "run_id", None), getattr(args, "out_dir", None)
    if args.output and (name or out_dir):
        flag = "--name" if name else "--out-dir"
        raise InputError(f"--out {args.output} writes one {what} file and no run directory, which {flag} names: "
                         "give one of them (docs/run-directories.md)")
    if not args.output:
        checked_home(name, out_dir)
    elif out_in_a_run:
        from dokimi.artifacts import run_id
        from dokimi.runs.rundir import refuse_copies
        from dokimi.runs.scan import runs_root

        refuse_copies(runs_root().path / run_id(), [("--out", args.output)])


def task_of(data: Any, product: str | None, answers: str) -> str:
    """The plan's task: ``--product``, else the answers file's ``library_name``, else the file's name."""
    library = data.get("library_name") if isinstance(data, dict) else None
    return product or (library if isinstance(library, str) and library else Path(answers).stem)


class ScoreRun:
    """The one cell of a scoring run in its run directory."""

    def __init__(self, run: RunDir, cell_id: str, judge: str | None) -> None:
        self.run = run
        self._cell_id = cell_id
        self._judge = judge

    def scored(self, count: int, detail: str) -> None:
        """Record the cell: ``inconclusive`` when ``count`` answers (or pairs, or questions) got a score, else
        ``infra_error``; ``detail`` says what was scored."""
        status = "inconclusive" if count else "infra_error"
        said = f"{detail}; {NO_VERDICT}" if count else detail
        self.run.record_cell(self._cell_id, status, model=self._judge, detail=said)


class CallRejected(SystemExit):
    """A paid call the model rejected (the sampling probe): exit 1, as a failed model call; in a scoring run the cell
    is ``infra_error`` with ``reason``, so run.json and result.v1 say why, not stderr alone."""

    def __init__(self, reason: str) -> None:
        from dokimi.exit_codes import EXIT_FAILURE

        super().__init__(EXIT_FAILURE)
        self.reason = reason


#: Where a leaf saves its artifact of a kind: the ``--out`` file, or the run directory's file of that kind.
PathOf = Callable[[str], Path]


def score_into(args: argparse.Namespace, score: Callable[[PathOf, ScoreRun | None], None], *, leaf: str,
               judge: str | None, task: str, inputs: list[tuple[str, str]], settings: tuple[str, ...] = (),
               check_report: bool = False) -> None:
    """Run ``score(path_of, scoring)``: into the ``--out`` file with no run directory, else in the run directory,
    ``scoring`` its cell for ``score`` to record once the artifact is saved.

    The plan's one cell is ``leaf`` scored by ``judge`` (``PROVIDER/MODEL``, None for no model) over ``task``.
    ``inputs`` are the ``(flag, path)`` files it reads, pinned by their content; ``settings`` the names of the
    other arguments that change the scores (a temperature, an escalation judge), pinned in the ``scorer`` subject.
    ``check_report`` refuses an unwritable ``--out`` (and the Markdown beside it) with exit 2 before ``score`` makes a judge call."""
    if args.output:
        if check_report:
            from dokimi.commands._output import check_report_outputs

            check_report_outputs(args.output)
        score(lambda kind: Path(args.output), None)
        return
    from dokimi.runs.arms_plan import arms_cell
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    cell = arms_cell(leaf, judge, task)
    values = tuple(f"{name}={getattr(args, name, None)!r}" for name in settings)
    with open_run(runs_root().path, name=args.run_id, out_dir=args.out_dir) as run:
        scoring = ScoreRun(run, cell["cell_id"], judge)
        try:
            run.write_plan(_plan(leaf, judge, task, inputs, values, cell))
            score(run.artifact_path, scoring)
        except CallRejected as exc:
            scoring.scored(0, exc.reason)
            raise
        finally:
            print(f"OK Run directory: {run.path}")


def _plan(leaf: str, judge: str | None, task: str, inputs: list[tuple[str, str]], settings: tuple[str, ...],
          cell: dict[str, Any]) -> dict[str, Any]:
    """The ``plan.v1`` of a scoring run: the files it reads and its scorer as subjects, the files as its suite."""
    from dokimi.subjects.scorecard import _digest_values

    files = [{"id": f"{flag} {path}", "kind": "input", "sha": None, "fingerprint": _digest_values((path,))}
             for flag, path in inputs]
    # The settings go in as one text, so a value cannot be read as a file of that name.
    scorer = {"id": "scorer", "kind": "scorer", "sha": None,
              "fingerprint": _digest_values((json.dumps([leaf, judge, *settings]),))}
    return {
        "subjects": [*files, scorer],
        "suites": [{"id": task, "hash": str(_digest_values(tuple(path for _, path in inputs))),
                    "reasons": [flag for flag, _ in inputs]}],
        "models": [judge],
        "harnesses": [f"eval score {leaf}"],
        "grader": {"id": f"{leaf}:{judge}" if judge else leaf, "digest": None},
        "varied_variable": "none",  # one cell: nothing is varied
        "cells": [cell],
        "budget": {"cells": 1},
    }


def save_report(kind: str, payload: dict[str, Any], render: Callable[[], str], out: Path, scoring: ScoreRun | None,
                count: int, detail: str) -> str:
    """Save the ``kind`` file at ``out``, record ``scoring``'s cell (in a run directory), then render the Markdown
    report and write it beside the file: the JSON first, as the paid calls are in it and a rendering error must
    not lose them. Returns the report; a file that cannot be written exits 2."""
    from dokimi.commands._output import save_artifact_or_exit, write_text_or_exit
    from dokimi.exit_codes import EXIT_USAGE

    save_artifact_or_exit(kind, payload, out, code=EXIT_USAGE)
    if scoring is not None:
        scoring.scored(count, detail)
    markdown = render()
    write_text_or_exit(out.with_suffix(".md"), markdown, code=EXIT_USAGE)
    return markdown
