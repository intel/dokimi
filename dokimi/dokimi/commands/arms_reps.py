# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``arms run --reps N``: answer and judge the question set N times, then pool the reps.

Each repetition is a whole ``arms.v1`` run saved in the run directory as ``arms.v1.rep<k>.json`` (and its
report as ``arms.v1.rep<k>.md``), the per-repetition files ``eval headroom`` reads. ``arms_reps.v1.json``
there holds the pooled comparison (:func:`dokimi.eval.arms_reps.pool_reps`) and ``arms_reps.v1.md`` its
report; ``--out`` and ``--out-md`` get copies. A repetition that stops is saved and the run exits 1 without
pooling (docs/run-directories.md).
"""

from __future__ import annotations

import sys
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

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


def run_reps(reps: int, prepared: PreparedArms, config: ArmsRunConfig, questions: list[dict],
             out_json: Path, out_md: Path, io: Any, *, rep_json: Path,
             on_rep: Callable[[int, dict], None]) -> None:
    """Run *prepared* *reps* times, save each rep and the pooled comparison, and print the verdicts.

    Each rep is saved as the ``.rep<k>`` sibling of *rep_json* (its report beside it), then handed with its
    number to *on_rep*; the pool goes to *out_json* and its report to *out_md*. A rep that fails raises
    ``ValueError`` naming it and the reps saved before it. *io* is :mod:`dokimi.commands.arms`, whose
    checkpoint and save helpers each rep uses (passed in, not imported, so the two modules do not import
    each other)."""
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
        this_json = rep_path(rep_json, k)
        partial = io._Partial(this_json)
        partial.name()
        print(f"Repetition {k} of {reps}", file=sys.stderr)
        try:
            output = run_prepared(prepared, config, questions, on_partial=partial.save)
        except EmptyQuestionError:
            raise
        except (ValueError, OSError, RecursionError) as exc:
            kept = f"; repetitions saved: {', '.join(map(str, saved))}" if saved else ""
            raise ValueError(f"repetition {k}: {exc}{partial.note()}{kept}") from exc
        try:
            io._save_arms_output(output, this_json, this_json.with_suffix(".md"), partial)
        finally:  # once its file is saved, also when its report then cannot be written
            if this_json.is_file():
                on_rep(k, output)
        saved.append(this_json)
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
