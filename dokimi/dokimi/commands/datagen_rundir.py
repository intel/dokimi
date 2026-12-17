# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The run directory of ``eval personas discover`` and ``eval questions generate|analyze|refine|review``
(#94 R2, R-18; docs/run-directories.md, `eval personas discover` and `eval questions`).

With ``--out-dir DIR`` the leaf runs in that run directory: its plan has one cell, the leaf over the product
with its model, opened once the inputs are read and the spend gate let the run go (a dry run or a refusal
makes no directory); the leaf's artifact is ``<schema_version>.json`` in it, and ``--out FILE`` gets a copy
once the run has ended. Without ``--out-dir`` the leaf writes where it wrote before. The routing leaves open
theirs through :func:`leaf_run` too (``commands/routing_rundir.py``).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.runs.rundir import RunDir

#: The artifact of a data-generation leaf has no verdict of its own: a review or an eval reads it.
NO_VERDICT = "no verdict of its own"


def add_out_dir(parser: argparse.ArgumentParser, what: str) -> None:
    """``--out-dir``, the run directory; ``what`` the leaf's files in it."""
    cli_flags.add(parser, "output", "--out-dir", default=None, dest="out_dir", metavar="DIR",
                  help=f"Run in this new run directory: run.json, plan.v1, result.v1 and {what}; --out is then a "
                       "copy (docs/run-directories.md)")


def refuse_run_files(args: argparse.Namespace) -> None:
    """With --out-dir, before anything is read or written: :func:`refuse_out_dir` with --out as the copy."""
    if getattr(args, "out_dir", None) is not None:
        refuse_out_dir(Path(args.out_dir), args.output)


def refuse_out_dir(out_dir: Path, copy: str | None) -> None:
    """The run directory ``out_dir`` is new or empty, and its ``copy`` (``--out``, None when not given) is a file
    outside every run directory that does not hold it and that a save can write (docs/run-directories.md)."""
    from dokimi.commands._output import check_artifact_output
    from dokimi.runs.rundir import refuse_copies, refuse_taken

    refuse_taken(out_dir)
    refuse_copies(out_dir, [("--out", copy)])
    if copy:
        check_artifact_output(copy)


def read_run(args: argparse.Namespace, dest: str, kind: str, flag: str) -> None:
    """Let ``flag`` (``args.<dest>``) name a run: a run directory, or a run's id or name under the runs root, reads
    the ``kind`` artifact it lists; a file reads as before (docs/runs.md, `Reading a run`)."""
    from dokimi.runs.resolve import resolve

    setattr(args, dest, resolve(getattr(args, dest), kind, flag=flag))


def output_path(args: argparse.Namespace, run: LeafRun | None, kind: str, default: str) -> Path:
    """Where the leaf saves its ``kind`` artifact: in the run directory, else ``--out``, else ``default``."""
    if run is not None:
        return run.path(kind)
    return Path(args.output) if args.output else Path(default)


def digest(value: Any) -> str:
    """The sha256 of ``value`` as sorted JSON: what a plan pins an input or a setting by."""
    text = json.dumps(value, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


class LeafRun:
    """The one cell of a data-generation leaf in its run directory."""

    def __init__(self, run: RunDir, cell: dict[str, Any]) -> None:
        self.run = run
        self._cell = cell

    def path(self, kind: str) -> Path:
        """The run's file of ``kind``, listed in run.json once it is there."""
        return self.run.artifact_path(kind)

    def made(self, ok: bool, detail: str) -> None:
        """Record the cell once the artifact is saved: ``inconclusive`` when ``ok`` (a generated or reviewed set
        has no verdict of its own), else ``infra_error`` (every call failed); ``detail`` says what came out."""
        self.record("inconclusive" if ok else "infra_error", f"{detail}; {NO_VERDICT}" if ok else detail)

    def record(self, status: str, detail: str) -> None:
        self.run.record_cell(self._cell["cell_id"], status, model=self._cell["model"], detail=detail)


@contextlib.contextmanager
def leaf_run(args: argparse.Namespace, *, leaf: str, model: str | None, task: str, inputs: dict[str, Any],
             settings: dict[str, Any], harness: str | None = None) -> Iterator[LeafRun | None]:
    """The run directory of --out-dir around the leaf's calls and its save, or None without --out-dir.

    The plan's one cell is ``leaf`` over ``task`` (the product) with ``model`` (``PROVIDER/MODEL``, None for a
    run that calls no model); its harness is the command, ``harness`` (``eval <leaf>`` when None). ``inputs`` are what the leaf read, by its flag (``--personas``: the list), each a
    subject pinned by the digest of its content; ``settings`` the other arguments that change the artifact,
    pinned in the grader. A stop inside the block ends the run as runs/rundir.py says."""
    if getattr(args, "out_dir", None) is None:
        yield None
        return
    from dokimi.runs.arms_plan import arms_cell
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    cell = arms_cell(leaf, model, task)
    with open_run(runs_root().path, out_dir=args.out_dir) as run:
        run.write_plan(_plan(leaf, model, task, inputs, settings, cell, harness or f"eval {leaf}"))
        yield LeafRun(run, cell)


def _plan(leaf: str, model: str | None, task: str, inputs: dict[str, Any], settings: dict[str, Any],
          cell: dict[str, Any], harness: str) -> dict[str, Any]:
    """The ``plan.v1`` of a data-generation run: its inputs as subjects and, together, as its suite."""
    subjects = [{"id": flag, "kind": "input", "sha": None, "fingerprint": digest(value)}
                for flag, value in inputs.items()]
    return {
        "subjects": subjects,
        "suites": [{"id": task, "hash": digest([s["fingerprint"] for s in subjects]), "reasons": list(inputs)}],
        "models": [model],
        "harnesses": [harness],
        "grader": {"id": leaf, "digest": digest({"leaf": leaf, "model": model, **settings})},
        "varied_variable": "none",  # one cell: nothing is varied
        "cells": [cell],
        "budget": {"cells": 1},
    }


@contextlib.contextmanager
def invalid_if_rejected(run: LeafRun | None, kind: str) -> Iterator[None]:
    """Record the cell ``invalid`` with the error when the ``kind`` schema refuses a save inside the block, then
    let the refusal go on to the leaf's own exit (docs/run-directories.md: a set the save refuses is invalid)."""
    from dokimi.artifacts import ArtifactValidationError

    try:
        yield
    except ArtifactValidationError as exc:
        if run is not None:
            run.record("invalid", f"{kind} artifact rejected: {exc}")
        raise


def copy_out(args: argparse.Namespace, kind: str, saved: Path | None) -> None:
    """The --out copy of the run's ``kind`` artifact at ``saved`` (:func:`copy_artifact`); nothing without
    --out-dir (--out is then the artifact itself) or without --out."""
    if getattr(args, "out_dir", None) is None or not args.output or saved is None:
        return
    copy_artifact(kind, saved, Path(args.output))


def copy_artifact(kind: str, saved: Path, dest: Path) -> None:
    """Copy the run's ``kind`` artifact at ``saved`` to ``dest``, once the run has ended, as tools preference and
    repo scan write theirs. Exit 2 when it cannot be written."""
    from dokimi.artifacts import load_artifact, save_artifact

    try:
        save_artifact(kind, load_artifact(kind, saved), dest)
    except OSError as exc:
        raise InputError(f"cannot write {dest}: {exc.strerror or exc}") from exc
    print(f"✓ Copied to {dest}")
