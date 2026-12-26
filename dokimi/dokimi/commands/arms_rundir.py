# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``arms run`` and ``arms matrix-run`` in a run directory (#94 R2, R-3; docs/run-directories.md).

The directory is ``--out-dir DIR``, else ``<runs root>/<--name>``, else ``<runs root>/<run_id>``
(:func:`dokimi.runs.rundir.open_run`). It holds the run's plan, a ``result.v1`` status per planned cell
(:mod:`dokimi.runs.arms_plan`) and the artifacts, each listed in ``run.json``; ``--out`` and ``--out-md``
get copies once the run has ended. :func:`run_home` checks the directory and the copies before the first paid call.
"""

from __future__ import annotations

import argparse
import contextlib
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.commands.lost_calls import exit_if_calls_lost
from dokimi.eval.call_counts import Calls, run_calls
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError, read_json_input
from dokimi.runs.arms_plan import NO_VERDICT

if TYPE_CHECKING:  # mutation-ok[negate-condition]: type-only names; annotations are strings under `from __future__ import annotations`
    from dokimi.eval.arms_run import ArmsRunConfig, PreparedArms
    from dokimi.eval.cells import MatrixCellDescriptor
    from dokimi.runs.rundir import RunDir


def _copies(args: argparse.Namespace) -> tuple[Path | None, Path | None]:
    """--out and --out-md, the copies of the run's primary artifact and its report; --out alone also
    copies the report, beside it as ``.md``."""
    out_json = Path(args.out_json) if args.out_json else None
    out_md = Path(args.out_md) if args.out_md else (out_json.with_suffix(".md") if out_json else None)
    return out_json, out_md


def resume_source(args: argparse.Namespace) -> Path | None:
    """The --resume-from checkpoint, refused when a --out or --out-md copy would replace it."""
    source = getattr(args, "resume_from", None)
    if source is None:
        return None
    resume_from = Path(source)
    if any(copy is not None and _same_path(resume_from, copy) for copy in _copies(args)):
        raise InputError(f"--resume-from {resume_from}: choose a different path for --out and --out-md")
    return resume_from


def checkpoint_outputs(args: argparse.Namespace, home: Path) -> tuple[tuple[str, Path], ...]:
    """The files a single run writes, each with the flag that names it, for the checkpoint's check that none
    is inside a skill directory: the run directory's ``arms.v1.json`` (its partial file is beside it) and the copies."""
    run_flag = "--out-dir" if getattr(args, "out_dir", None) else "run directory"
    copies = zip(("--out", "--out-md"), _copies(args), strict=True)
    return ((run_flag, home / "arms.v1.json"), *((flag, path) for flag, path in copies if path is not None))


def run_home(args: argparse.Namespace) -> Path:
    """The run directory :func:`~dokimi.runs.rundir.open_run` gives this run, checked before any paid call:
    a bad --name, --name with --out-dir, a directory that holds files or cannot be made, or a --out / --out-md
    copy that is refused (docs/run-directories.md) is an :class:`InputError` (exit 2)."""
    from dokimi.runs.rundir import refuse_copies

    home = checked_home(getattr(args, "run_name", None), getattr(args, "out_dir", None))
    out_json, out_md = _copies(args)
    refuse_copies(home, [("--out", out_json), ("--out-md", out_md)])
    if out_json is not None and out_md is not None and _same_path(out_json, out_md):
        raise InputError(f"--out and --out-md are both {out_json}: the report's copy would replace the "
                         "comparison's; give --out-md another file")
    if out_json is not None and out_md is not None and _nested(out_json, out_md):
        raise InputError(f"--out {out_json} and --out-md {out_md}: one would be a directory holding the other; "
                         "give two files that are not inside each other")
    for copy in (path for path in (out_json, out_md) if path is not None):
        _refuse_unwritable(copy)
    return home


def checked_home(name: str | None, out_dir: str | None) -> Path:
    """The run directory :func:`~dokimi.runs.rundir.open_run` gives a run of this ``name`` or ``out_dir``, checked
    before any paid call and making nothing: a bad name, a name with an output directory, or a directory that holds
    files or cannot be made is an :class:`InputError` (exit 2, docs/run-directories.md)."""
    from dokimi.runs.rundir import refuse_taken, run_path
    from dokimi.runs.scan import runs_root
    from dokimi.write_probe import can_write

    home = run_path(runs_root().path, name, out_dir)
    refuse_taken(home)
    # an empty directory there is the run's: it takes run.json itself
    blocked = (None if can_write(home) else home) if home.is_dir() else _unwritable_parent(home, make_dir=True)
    if blocked is not None:
        raise InputError(f"cannot make run directory {home}: {blocked} is not a writable directory")
    return home


def _same_path(a: Path, b: Path) -> bool:
    """Whether *a* and *b* name one file: the same resolved path, or one file through a hard link."""
    try:
        return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))
    except (OSError, RuntimeError):  # unresolvable: the copy check after this one names it
        return False


def _nested(a: Path, b: Path) -> bool:
    """Whether one of *a* and *b* is a directory on the other's path, so writing one breaks the other."""
    try:
        ra, rb = a.resolve(), b.resolve()
    except (OSError, RuntimeError):  # unresolvable: the copy check after this one names it
        return False
    return ra in rb.parents or rb in ra.parents


def _refuse_unwritable(copy: Path) -> None:
    """A copy written once the run has ended must be writable before the run pays for anything: the file
    :func:`_copy` writes (the copy, or what a symlink there points to) not a directory, and its nearest existing
    parent a directory that takes the file (and the ones made to reach it)."""
    from dokimi.artifacts import _write_target

    try:
        target = _write_target(copy)
    except OSError as exc:  # a symlink into a missing directory, or a link loop
        raise InputError(f"cannot write {copy}: {exc}") from exc
    if target.is_dir():
        raise InputError(f"cannot write {copy}: it is a directory")
    blocked = _unwritable_parent(target, make_dir=False)
    if blocked is not None:
        raise InputError(f"cannot write {copy}: {blocked} is not a writable directory")


def _unwritable_parent(path: Path, *, make_dir: bool) -> Path | None:
    """The nearest existing parent of ``path`` when it cannot take ``path`` (a file, or a directory that
    refuses the write, or the directories made to reach it), else None. ``make_dir``: ``path`` is a directory."""
    from dokimi.write_probe import can_write

    parent = next((p for p in path.parents if p.exists() or p.is_symlink()), None)
    if parent is None or (parent.is_dir() and can_write(parent, make_dir=make_dir or parent != path.parent)):
        return None
    return parent


def _open(args: argparse.Namespace) -> RunDir:
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    return open_run(runs_root().path, name=getattr(args, "run_name", None), out_dir=getattr(args, "out_dir", None))


def _judge(config: ArmsRunConfig) -> str | None:
    """The grader the plan names: the judge as ``provider/model``, and its panel roles; None unjudged."""
    if not config.judge:
        return None
    return f"{config.judge_provider}/{config.judge_model}" + (f"+panel:{config.judge_panel}" if config.judge_panel else "")


def _copy(src: Path, dst: Path | None) -> None:
    """Copy a file of the ended run to ``dst`` as a new file (a ``dst`` hard-linked to another run's file leaves
    that file as it was; a symlink there stays, and the file it resolves to is replaced, as save_artifact does);
    an :class:`InputError` (exit 2) names a ``dst`` that cannot be written, and the run stays recorded."""
    from dokimi.artifacts import _write_target
    from dokimi.atomic_write import write_bytes_atomic

    if dst is None:
        return
    try:
        write_bytes_atomic(_write_target(dst), src.read_bytes())
    except OSError as exc:
        raise InputError(f"cannot write {dst}: {exc}") from exc
    print(f"OK Copied {src.name} to {dst}")


def run_arms(args: argparse.Namespace, prepared: PreparedArms, config: ArmsRunConfig, questions: list[dict],
             specs: list[str], io: Any) -> None:
    """``arms run`` once *prepared* is set up: answer (``--reps`` times) in the run directory, then copy,
    print and exit as the run ended. A failed run is recorded ``failed`` and exits 1."""
    reps = getattr(args, "reps", 1)  # a caller that builds its own Namespace runs once
    out_json, out_md = _copies(args)
    try:
        with _open(args) as run:  # run_home checked it before any paid call
            try:
                output, kept, calls = _answer(run, prepared, config, (questions, args.questions), specs, reps, io)
            finally:
                for path in sorted(run.path.glob("arms.v1*.json")):  # each rep's file and a stopped one's partial file
                    run.add_artifact("arms", path)
    except InputError:  # EmptyQuestionError is one
        raise  # a bad input record, a refused directory or partial file: cli.main reports it (exit 2)
    except (ValueError, OSError, RecursionError) as exc:  # the run is recorded failed
        print(f"Error running arms: {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    primary = run.path / ("arms_reps.v1.json" if reps > 1 else "arms.v1.json")
    _copy(primary, out_json)
    _copy(primary.with_suffix(".md"), out_md)
    print(f"OK Run directory:         {run.path}")
    if reps == 1:
        io._print_summary(output, args.baseline_arm)
        io._print_ask_block(output)
        io._exit_if_terminated(output, kept)  # a run-wide stop keeps its own message
    if getattr(args, "exit_on_lost_calls", True):  # `skill pilot` runs this as a step and goes on to score
        exit_if_calls_lost(calls, primary)


def _answer(run: RunDir, prepared: PreparedArms, config: ArmsRunConfig, questions: tuple[list[dict], str],
            specs: list[str], reps: int, io: Any) -> tuple[dict, str, Calls]:
    """The plan, the answers and their cells' statuses; returns the single run's ``arms.v1`` output
    (an empty dict for ``--reps``, whose pool is saved and printed by :func:`run_reps`), the note naming
    the partial file a provider stop keeps for ``--resume-from``, and the model calls lost and kept. *questions* is the
    loaded set and its file. A failure while it answers is a ``ValueError`` (exit 1) naming what it kept,
    as :func:`run_reps` raises one; a bad question record (``EmptyQuestionError``) passes through."""
    from dokimi.commands.arms_reps import rep_path, run_reps
    from dokimi.eval.arms_run import run_prepared
    from dokimi.eval.question_text import EmptyQuestionError
    from dokimi.runs.arms_plan import answerer_subject, arms_cell, arms_plan, record_arms

    runner = prepared.runner
    arms, product = runner.arm_names, config.product

    def cells(rep: int) -> dict[str, str]:
        return {arm: arms_cell(arm, runner.model, product, rep)["cell_id"] for arm in arms}

    planned = [arms_cell(arm, runner.model, product, rep) for rep in range(1, reps + 1) for arm in arms]
    plan = arms_plan(specs=specs, questions=questions[1], product=product, cells=planned,
                     harnesses=[config.harness], judge=_judge(config))
    plan["subjects"].append(answerer_subject(config.provider, runner.model, config.harness, config.plugins))
    run.write_plan(plan)
    arms_json = run.artifact_path("arms")
    if reps > 1:
        pooled = run.artifact_path("arms_reps")
        outputs = run_reps(reps, prepared, config, questions[0], pooled, pooled.with_suffix(".md"), io,
                           rep_json=arms_json,
                           on_rep=lambda k, out: record_arms(run, out, str(rep_path(arms_json, k)), cells(k)))
        return {}, "", run_calls(outputs)
    partial = io._Partial(arms_json)
    partial.name()  # a partial file that cannot be named is refused before any answer is paid for
    try:
        output = run_prepared(prepared, config, questions[0], on_partial=partial.save)
    except EmptyQuestionError:
        raise
    except (ValueError, OSError, RecursionError) as exc:
        raise ValueError(f"{exc}{partial.note()}") from exc
    try:
        # a provider stop keeps the partial file: --resume-from reads it
        io._save_arms_output(output, arms_json, arms_json.with_suffix(".md"), None if output.get("terminated") else partial)
    finally:  # once its arms.v1 file is saved, also when its report then cannot be written
        if arms_json.is_file():
            record_arms(run, output, str(arms_json), cells(1))
    return output, partial.note(), run_calls([output])


def run_matrix(args: argparse.Namespace, config: ArmsRunConfig, io: Any) -> None:
    """``arms matrix-run`` in the run directory: opened once every cell is set up, so a cell refused in
    setup writes nothing; each cell's arms get their status from the file it saved, also on a stop."""
    from dokimi.eval.cells import load_matrix_cells

    home = run_home(args)
    out_json, out_md = _copies(args)
    rollup = home / "matrix-rollup.json"  # the layout of a subjects run product: cells/, plugin deltas beside it
    with contextlib.ExitStack() as stack:
        opened: list[tuple[RunDir, list[MatrixCellDescriptor], list[str]]] = []

        def open_run() -> None:  # the inputs are checked by now: loading them again cannot fail
            cells = load_matrix_cells(args.matrix_cells)
            specs = io._parse_arm_specs(args.arms)
            arms = arm_names(specs, top_k=config.top_k, rerank_threshold=config.rerank_threshold)
            run = stack.enter_context(_open(args))
            opened.append((run, cells, arms))
            run.write_plan(_matrix_plan(config, cells, specs, arms, args.questions))

        try:
            outputs = io.run_matrix(config, arms=args.arms, questions=args.questions, matrix_cells=args.matrix_cells,
                                    out_dir=home, out_json=rollup, out_md=rollup.with_suffix(".md"),
                                    plugin_deltas=args.plugin_deltas, on_ready=open_run)
        finally:  # a stop in a later cell keeps the cells saved before it measured and listed
            for run, cells, arms in opened:
                record_matrix_dir(run, config.product, cells, arms, home, rollup)
    _copy(rollup, out_json)
    _copy(rollup.with_suffix(".md"), out_md)
    print(f"OK Run directory:         {home}")
    exit_if_calls_lost(run_calls(outputs), rollup)


def arm_names(specs: list[str], *, top_k: int, rerank_threshold: float) -> list[str]:
    """The runtime names of the arms of *specs*, as the arms runner names them (a plugin keeps the name):
    the names a matrix cell's plan cells and statuses are keyed by, here and in ``subjects run``."""
    from dokimi.treatments import create_treatments

    return [t.name for t in create_treatments(specs, top_k=top_k, rerank_threshold=rerank_threshold)]


def _matrix_plan(config: ArmsRunConfig, cells: list[MatrixCellDescriptor], specs: list[str], arms: list[str],
                 questions: str) -> dict:
    from dokimi.eval.arms_run import cell_config
    from dokimi.runs.arms_plan import arms_plan, matrix_cell, matrix_subjects

    plan = arms_plan(specs=specs, questions=questions, product=config.product,
                     cells=[matrix_cell(cell, arm, config.product) for cell in cells for arm in arms],
                     harnesses=[cell.harness for cell in cells], judge=_judge(cell_config(config, cells[0])))
    plan["subjects"] += matrix_subjects(cells)
    return plan


def record_matrix_dir(run: RunDir, product: str, cells: list[MatrixCellDescriptor], arms: list[str],
                      out_dir: Path, rollup: Path, *, no_verdict: str = NO_VERDICT) -> None:
    """Give a matrix's cells the status of the ``arms.v1`` files it saved in ``out_dir/cells``, and list
    those, a stopped cell's partial file, the rollup and the plugin deltas in run.json."""
    from dokimi.artifacts import safe_file_name
    from dokimi.runs.arms_plan import record_matrix

    saved = {cell.name: out_dir / "cells" / f"{safe_file_name(cell.name)}.json" for cell in cells}
    record_matrix(run, product, cells, arms, {name: path for name, path in saved.items() if _is_saved(path)},
                  no_verdict=no_verdict)
    run.add_artifact("matrix_rollup", rollup)
    for path in sorted((out_dir / "cells").glob("*.json")):  # finished cells and a stopped one's partial file
        run.add_artifact("arms", path)
    for path in sorted(out_dir.glob("plugin-delta-*.json")):
        run.add_artifact("plugin_delta", path)


def _is_saved(path: Path) -> bool:
    """Whether a matrix cell saved ``path``, and can be read. A file the user cannot stat or read, or one that
    is not UTF-8 JSON, is a refusal naming it, not a traceback; reading it here keeps that refusal ahead of any
    run.json write for the product."""
    try:
        mode = path.stat().st_mode  # Path.is_file() suppresses permission errors on Python 3.14.
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:  # e.g. a parent directory the user cannot search
        reason = getattr(exc, "strerror", None) or exc
        raise InputError(f"cannot read {path}: {reason}") from exc
    if not stat.S_ISREG(mode):
        return False
    read_json_input(path)  # a file mode 000 is stat-able but not readable; a truncated one is not JSON
    return True
