# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``arms run --reps N``: answer and judge the question set N times, then pool the reps.

Each repetition is a whole ``arms.v1`` run saved beside ``--out`` as ``<stem>.rep<k>.json`` (and its
report as ``<md stem>.rep<k>.md``), the per-repetition files ``eval headroom`` reads. ``--out`` then
holds the ``arms_reps.v1`` pooled comparison (:func:`dokimi.eval.arms_reps.pool_reps`) and
``--out-md`` its report. A repetition that stops is saved and the run exits 1 without pooling.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError

if TYPE_CHECKING:  # mutation-ok[negate-condition]: type-only names; annotations are strings under `from __future__ import annotations`
    from dokimi.eval.arms_run import ArmsRunConfig, PreparedArms


def refuse_replayed_reps(reps: int) -> None:
    """Refuse ``--reps`` above 1 while the response cache is on: every rep after the first would
    replay the first one's answers and judgements, so the reps would show no noise at all."""
    from dokimi.caching import RESPONSE_CACHE_ENV, response_cache_dir

    if reps < 2:
        return
    try:
        cache = response_cache_dir()
    except ValueError:
        cache = None  # a misconfigured cache: the run's own check reports it
    if cache is not None:
        raise InputError(f"--reps {reps} with {RESPONSE_CACHE_ENV} set would replay the first repetition's "
                         f"answers in every other one, measuring no noise; unset {RESPONSE_CACHE_ENV} to repeat")


def refuse_unjudged_reps(reps: int, config: ArmsRunConfig) -> None:
    """Refuse ``--reps`` above 1 without ``--judge``: with no scores every repetition pools nothing."""
    if reps > 1 and not config.judge:
        raise InputError(f"--reps {reps} needs --judge: with no judge nothing is scored, so the {reps} repetitions "
                         "would be paid for and every verdict would be inconclusive")


def rep_path(path: Path, k: int) -> Path:
    """``<stem>.rep<k><suffix>`` beside *path*."""
    return path.with_name(f"{path.stem}.rep{k}{path.suffix}")


def refuse_stale_reps(*outs: Path) -> None:
    """Refuse a run whose ``<stem>.rep<k><suffix>`` files already exist beside an ``--out`` / ``--out-md``.

    Rerunning over them would overwrite what an earlier pooled file lists as its ``inputs`` (and leave the
    ``.rep4`` of a ``--reps 5`` beside the pool of a later ``--reps 3``), so no file would say which run it belongs to."""
    for out in outs:
        pattern = re.compile(re.escape(out.stem) + r"\.rep\d+" + re.escape(out.suffix))
        found = sorted(p for p in out.parent.glob("*") if pattern.fullmatch(p.name)) if out.parent.is_dir() else []
        if found:
            raise InputError(f"{found[0]} is left from an earlier --reps run and would be overwritten; remove the "
                             f"earlier repetition files or choose another --out / --out-md")


def refuse_colliding_outputs(reps: int, out_json: Path, out_md: Path) -> None:
    """Refuse a run in which two of the files it writes would be the same path.

    The files are ``--out``, ``--out-md`` and each repetition's JSON and report; a collision would overwrite a
    saved repetition (one the pool lists as an input) with a report or with the pool itself."""
    seen: dict[Any, str] = {}
    paths = [("--out", out_json), ("--out-md", out_md)]
    for k in range(1, reps + 1):
        paths += [(f"repetition {k} JSON", rep_path(out_json, k)), (f"repetition {k} report", rep_path(out_md, k))]
    for label, path in paths:
        # A hard link has its own resolved path but writes through to the same file, so an existing path is
        # keyed by (device, inode).
        try:
            st = path.stat()
            key: Any = (st.st_dev, st.st_ino)
        except OSError:
            key = path.resolve()
        if key in seen:
            raise InputError(f"{label} and {seen[key]} are both {path}; give --out and --out-md different "
                             "stems so no repetition file is overwritten")
        seen[key] = label


def run_reps(reps: int, prepared: PreparedArms, config: ArmsRunConfig, questions: list[dict],
             out_json: Path, out_md: Path, io: Any) -> None:
    """Run *prepared* *reps* times, save each rep and the pooled comparison, and print the verdicts.

    *io* is :mod:`dokimi.commands.arms`, whose checkpoint and save helpers each rep uses (passed in, not
    imported, so the two modules do not import each other)."""
    from dokimi.eval.arms_reps import pool_reps
    from dokimi.eval.arms_run import run_prepared
    from dokimi.eval.judge_context import JudgeContextStore
    from dokimi.eval.question_text import EmptyQuestionError
    from dokimi.report.arms_reps_report import render_arms_reps_report

    runner = prepared.runner
    base_seed = runner.seed
    outputs: list[dict] = []
    saved: list[Path] = []
    for k in range(1, reps + 1):
        # A pinned seed would ask the same sample every rep; each rep takes the next seed, recorded in its run_config.
        runner.seed = None if base_seed is None else base_seed + k - 1
        # Each rep judges as a fresh run: the same key stored again with other skills would be marked ambiguous
        # and fall back to snippets, and the judge's usage would carry the earlier reps' calls into this file.
        runner.judge_context = JudgeContextStore(runner.judge_context_mode)
        _reset_judge_usage(prepared.judge)
        rep_json, rep_md = rep_path(out_json, k), rep_path(out_md, k)
        partial = io._Partial(rep_json)
        partial.name()
        print(f"Repetition {k} of {reps}", file=sys.stderr)
        try:
            output = run_prepared(prepared, config, questions, on_partial=partial.save)
        except EmptyQuestionError:
            raise
        except (ValueError, OSError, RecursionError) as exc:
            kept = f"; repetitions saved: {', '.join(map(str, saved))}" if saved else ""
            print(f"Error running arms: repetition {k}: {exc}{partial.note()}{kept}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)
        io._save_arms_output(output, rep_json, rep_md, partial)
        saved.append(rep_json)
        if output.get("terminated"):
            print(f"Repetition {k} stopped: the {len(saved)} saved repetition(s) are not pooled.", file=sys.stderr)
            io._exit_if_terminated(output)
        outputs.append(output)
    runner.seed = base_seed

    pooled = pool_reps(outputs, baseline_arm=config.baseline_arm, correction=config.stats_correction)
    pooled = {"library_name": config.product, **pooled, "inputs": [str(p) for p in saved]}
    io._save_artifact_or_exit("arms_reps", pooled, out_json)
    print(f"OK Saved pooled comparison: {out_json}")
    io._write_report(out_md, render_arms_reps_report(pooled))
    print(f"OK Saved pooled report:     {out_md}")
    print_pooled(pooled)


def _reset_judge_usage(judge: Any) -> None:
    """Zero a judge's call, token and cost counters, so the next rep's ``judge_metrics`` hold its own spend."""
    spend = getattr(judge, "_spend", None)
    if spend is None:
        return
    with judge._usage_lock:
        judge._spend = type(spend)()
        judge._redrawn_judgements = 0


def print_pooled(pooled: dict) -> None:
    """The console lines of a pooled comparison: each treatment arm's pooled delta, noise floor and verdict."""
    from dokimi.report import fmt

    print(f"\nPaired delta vs {pooled['baseline_arm']} over {pooled['reps']} repetitions:")
    for arm, cmp in pooled["comparisons"].items():
        test = cmp.get("test") or {}
        delta = test.get("delta_mean")
        floor = cmp.get("noise_floor")
        delta_s = fmt.ci_end(delta, missing="n/a")
        floor_s = fmt.ci_end(floor, missing="n/a").lstrip("+")
        print(f"  {arm:<24} {delta_s} (noise floor {floor_s}): {cmp['verdict'].replace('_', ' ')}")
