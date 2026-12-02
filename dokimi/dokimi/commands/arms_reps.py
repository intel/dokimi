# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``arms run --reps N``: answer and judge the question set N times, then pool the reps.

Each repetition is a whole ``arms.v1`` run saved beside ``--out`` as ``<stem>.rep<k>.json`` (and its
report as ``<md stem>.rep<k>.md``), the per-repetition files ``eval headroom`` reads. ``--out`` then
holds the ``arms_reps.v1`` pooled comparison (:func:`dokimi.eval.arms_reps.pool_reps`) and
``--out-md`` its report. A repetition that stops is saved and the run exits 1 without pooling.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.utils import InputError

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


def rep_path(path: Path, k: int) -> Path:
    """``<stem>.rep<k><suffix>`` beside *path*."""
    return path.with_name(f"{path.stem}.rep{k}{path.suffix}")


def run_reps(reps: int, prepared: PreparedArms, config: ArmsRunConfig, questions: list[dict],
             out_json: Path, out_md: Path, io: Any) -> None:
    """Run *prepared* *reps* times, save each rep and the pooled comparison, and print the verdicts.

    *io* is :mod:`dokimi.commands.arms`, whose checkpoint and save helpers each rep uses (passed in, not
    imported, so the two modules do not import each other)."""
    from dokimi.eval.arms_reps import pool_reps
    from dokimi.eval.arms_run import run_prepared
    from dokimi.eval.question_text import EmptyQuestionError
    from dokimi.report.arms_reps_report import render_arms_reps_report

    runner = prepared.runner
    base_seed = runner.seed
    outputs: list[dict] = []
    saved: list[Path] = []
    for k in range(1, reps + 1):
        # A pinned seed would ask the same sample every rep; each rep takes the next seed, recorded in its run_config.
        runner.seed = None if base_seed is None else base_seed + k - 1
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


def print_pooled(pooled: dict) -> None:
    """The console lines of a pooled comparison: each treatment arm's pooled delta, noise floor and verdict."""
    print(f"\nPaired delta vs {pooled['baseline_arm']} over {pooled['reps']} repetitions:")
    for arm, cmp in pooled["comparisons"].items():
        test = cmp.get("test") or {}
        delta = test.get("delta_mean")
        floor = cmp.get("noise_floor")
        delta_s = "n/a" if delta is None else f"{delta:+.1f}"
        floor_s = "n/a" if floor is None else f"{floor:.1f}"
        print(f"  {arm:<24} {delta_s} (noise floor {floor_s}): {cmp['verdict'].replace('_', ' ')}")
