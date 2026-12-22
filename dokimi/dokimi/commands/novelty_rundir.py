# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`content novelty analyze --out-dir DIR`: the analysis in a run directory of its own (#94 R2, R-7;
docs/run-directories.md, `content novelty analyze`).

The run's plan has one cell per arm, opened before the first paid call; ``novelty.v1.json`` and the files
beside it (its report, the atom verdicts, the atoms, the view) are written in the directory, and a stop
the spend cap makes keeps ``novelty.v1.partial.json`` there, the run ``incomplete`` with the cap's reason.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from dokimi.files import InputError

#: The ``partial`` reasons of a stop the cap made (novelty_routing_report.partial_exit_code): the run's stop.
_BUDGET_REASONS = ("spend_cap", "call_cap", "no_price")


def refuse_run_files(args: argparse.Namespace) -> None:
    """With --out-dir, before any paid call: the directory is new or empty, and --out is a file outside every
    run directory that does not hold DIR and that a save can write (docs/run-directories.md)."""
    from dokimi.commands._output import check_artifact_output
    from dokimi.runs.rundir import refuse_copies, refuse_taken

    if args.out_dir is None:
        return
    refuse_taken(Path(args.out_dir))
    refuse_copies(Path(args.out_dir), [("--out", args.out_json)])
    if args.out_json:
        check_artifact_output(args.out_json)


def analyze_plan(args: argparse.Namespace, config, bundle, roles: dict[str, Any]) -> dict:
    """The plan.v1 of an analysis: one cell per arm (task the artifact, model the answerer as ``PROVIDER/MODEL``:
    one model id under another provider is another answerer), in --arms order.
    The subject is the artifact, pinned by the digest of the files it measures; the suite, the probes the run
    makes from it, by that digest, its name, description and frontmatter (the extractor is sent the first two,
    a shortened candidate keeps the third), the extractor and the settings that decide them (:func:`run_config`,
    the prompts' digest included); the grader by the judges, their aggregate, the second judge and the prompts."""
    from dokimi.novelty.analyze import run_config
    from dokimi.runner.plan import plan_cells

    answerer, judge, extractor = roles["answerer"], roles["judge"], roles["extractor"]
    settings = run_config(config)
    fingerprint = bundle.measured_digest()
    judge2 = roles["judge2"]
    grader = {"judges": [_model(judge), *(_model(c) for c in roles["panel"])], "aggregate": args.judge_aggregate,
              "judge2": None if judge2 is None else [*_model(judge2), args.judge2_frac],
              "prompts": settings["prompts_sha256"]}
    metadata = {"name": config.name, "description": config.description, "frontmatter": config.frontmatter}
    model = "/".join(_model(answerer))
    cells = plan_cells(config.arms, [model], [args.artifact])
    return {
        "subjects": [{"id": args.artifact, "kind": bundle.kind, "sha": None, "fingerprint": fingerprint}],
        "suites": [{"id": "probes", "hash": _digest({"artifact": fingerprint, "metadata": metadata,
                                                       "extractor": _model(extractor),
                                                       "placebo_text": config.placebo_text, "settings": settings}),
                    "reasons": ["--artifact"]}],
        "models": [model],
        "harnesses": ["novelty-probe"],
        "grader": {"id": "novelty-judge", "digest": _digest(grader)},
        "varied_variable": "arm",
        "cells": cells,
        "budget": {"cells": len(cells), "agent_calls": None, "cost_usd": args.max_usd},
    }


def _model(client) -> list[str]:
    return [client.provider, client.model]


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True)
    return "sha256:" + hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def analyze_in_run(args: argparse.Namespace, plan: dict, run_analysis: Callable[[], Any],
                   save: Callable[[Any, Path], dict[str, Path | None]],
                   judge2_stop: Callable[[], Any] = lambda: None) -> tuple[Any, dict[str, Path | None]]:
    """Run the analysis in the run directory --out-dir: its plan before ``run_analysis`` makes the first call,
    ``save(result, path)`` writing ``novelty.v1.json`` and the files beside it (it returns them by name), each
    arm's status once they are written, and the --out copy after the run has ended.

    A stop the cap made (``save`` raises the PartialStop of the partial file it kept) ends the run ``incomplete``
    with the cap's reason and raises that PartialStop (exit 3; 1 when a call failed earlier); a stop for any other
    reason ends the run by its cells, every arm ``not_run``. A second judge the cap stopped (``judge2_stop()``,
    the SpendCapReached ``save`` kept) ends it ``incomplete`` with that reason, its arms and analysis recorded;
    the caller exits on it. run.json does not list the partial file: it opens with
    ``status``, not its schema_version, so ``runs`` never reads it as a finished analysis (artifacts.py), and a run
    that listed it could not be exported."""
    from dokimi.commands.novelty_routing_report import PartialStop
    from dokimi.novelty.client import SpendCapReached
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    kept: PartialStop | None = None
    try:
        with open_run(runs_root().path, out_dir=args.out_dir) as run:
            run.write_plan(plan)
            result = run_analysis()
            try:
                saved = save(result, run.artifact_path("novelty"))
            except PartialStop as stop:
                if result.partial is None or result.partial["reason"] not in _BUDGET_REASONS:
                    raise
                kept = stop
                raise SpendCapReached(result.partial["message"], reason=result.partial["reason"]) from stop
            run.add_artifact("novelty_atoms", cast(Path, saved["atom verdicts"]))  # always written
            _record_arms(run, plan, result)
            regrade_stop = judge2_stop()
            if regrade_stop is not None and regrade_stop.reason in _BUDGET_REASONS:
                raise regrade_stop  # the run's stop; the caller exits on it once the copy is written
    except SpendCapReached as stop:
        if kept is not None:
            raise kept from None
        if stop is not judge2_stop():
            raise
    if args.out_json:
        saved["copy"] = _copy(result.artifact, Path(args.out_json))
    return result, saved


def _record_arms(run, plan: dict, result) -> None:
    """Each arm's result.v1 status: an arm has no verdict of its own, so one that answered a probe is
    ``inconclusive`` (its detail ``N of M probes answered``), and one whose every probe failed ``infra_error``.
    An arm with no probe (the extractor found nothing to measure) failed nothing: ``inconclusive``, ``0 of 0``."""
    runs = list(getattr(result.measure_result, "runs", None) or [])
    for cell in plan["cells"]:
        mine = [r for r in runs if r.arm == cell["arm"]]
        answered = sum(not r.errored for r in mine)
        status = "infra_error" if mine and not answered else "inconclusive"
        run.record_cell(cell["cell_id"], status, model=cell["model"],
                        detail=f"{answered} of {len(mine)} probes answered")


def _copy(payload: dict, dest: Path) -> Path:
    """The --out copy of ``novelty.v1.json``, written once the run has ended as tools preference and repo scan
    write theirs (save_artifact: a whole file or none, a read-only one replaced, as check_artifact_output
    lets through before the run); exit 2 when it cannot be."""
    from dokimi.artifacts import save_artifact

    try:
        save_artifact("novelty", payload, dest)
    except OSError as exc:
        raise InputError(f"cannot write {dest}: {exc.strerror or exc}") from exc
    return dest
