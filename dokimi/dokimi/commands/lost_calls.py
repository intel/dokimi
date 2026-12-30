# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The exit code of a leaf that saved its report after model calls were lost (docs/quickstart.md, "Exit codes").

A leaf counts what it lost (a call that raised, or a reply that did not parse after the retries) and what it kept,
and calls :func:`exit_if_lost` once its report is saved and its "saved" line printed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Sequence

from dokimi.commands.novelty_budget import exit_if_calls_failed
from dokimi.eval.call_counts import Calls, total
from dokimi.exit_codes import EXIT_FAILURE


def exit_if_calls_lost(calls: Calls, path: Path) -> None:
    """:func:`exit_if_lost` for the :class:`~dokimi.eval.call_counts.Calls` of a run."""
    exit_if_lost(calls.lost, calls.kept, "model call(s) failed", path)


def pipeline_calls(pipeline: Any) -> Calls:
    """``pipeline.calls``; a stand-in pipeline (tests) may not have it."""
    return getattr(pipeline, "calls", Calls())


def finish_benchmark_run(name: str, passes: list[dict], run_dir: Path) -> None:
    """The last line of ``benchmark run``: ``Done``, or exit 1 with the calls lost over every pass.

    One pass names its report; several (``--reps``) name the run directory, which keeps a copy of each."""
    calls = total(p.get("calls", Calls()) for p in passes if p)  # a stand-in pass (tests) may hold neither
    if not calls.lost:
        print(f"\n✅ Done: {name}")
        return
    exit_if_calls_lost(calls, passes[0]["report"] if len(passes) == 1 else run_dir)


def finish_batch(results: list[dict], failed: list[dict], run_dir: Path) -> None:
    """The summary of ``benchmark batch`` and its exit: 1 for a library that raised or that lost a model call."""
    counted = [(r, r.get("calls", Calls())) for r in results]  # a stand-in result (tests) may not hold them
    lost = [(r, calls) for r, calls in counted if calls.lost]
    middle = f"{len(lost)} lost model calls, " if lost else ""
    print(f"\n{'─'*50}")
    print(f"Batch complete: {len(results) - len(lost)} succeeded, {middle}{len(failed)} failed")
    for r, calls in counted:
        if not calls.lost:
            print(f"  ✅ {r['name']}")
    for r, calls in lost:
        print(f"  ⚠ {r['name']}: {calls.lost} of {calls.lost + calls.kept} model call(s) failed; "
              f"see {r['report']}")
    for f in failed:
        print(f"  ❌ {f['name']}: {f['error']}")
    exit_if_calls_lost(total(calls for _, calls in counted), run_dir)
    if failed:  # the run ends incomplete by its cells: the failed ones are infra_error
        sys.exit(EXIT_FAILURE)


def judge_unscored_exit(unscored: Sequence[Any], path: Path) -> None:
    """Exit 1 (a run failure) once the report at ``path`` is saved when a ``--judge`` judge left an answer unscored.

    A judge that scored none of its answers could not run (no key, an unknown model, a dead endpoint): it fails the
    run even when other measures still label every arm, and each such judge has its own line on stderr. A judge that
    scored some answers is a call lost while the run went on: one line on stderr says how many answers and the first
    error. Both exit 1 with or without ``--strict``, before its verdict."""
    if _name_dead_judges(unscored):
        sys.exit(EXIT_FAILURE)
    exit_if_calls_failed("; ".join(m.unscored_note() for m in unscored), path)


def _name_dead_judges(unscored: Sequence[Any]) -> bool:
    """One stderr line for each judge of ``unscored`` that scored none of its answers; True when there is one."""
    dead = [m for m in unscored if m.unscored == m.asked]
    for m in dead:
        print(f"Error: {m.name} ({m.kind}) scored none of its {m.asked} answers, first error: {m.first_error}",
              file=sys.stderr)
    return bool(dead)


def panel_lost_exit(judges: Sequence[Any], judged: Sequence[Sequence[Any]], path: Path) -> None:
    """The exit of ``eval score panel`` once its report at ``path`` is saved (docs/quickstart.md, "Exit codes").

    ``judges`` are the panel's configured judges and ``judged`` its verdicts, one list per question that made a
    call. Exit 1 when a question lacks a verdict (below its quorum) or a panelist gave no valid vote in the whole
    run, each with its line; lost votes that leave neither are one warning line and exit 0."""
    from dokimi.eval.cross_judge import Measure

    votes = [vote for question in judged for verdict in question for vote in verdict.votes]
    panelists = []
    for index, judge in enumerate(judges):  # by index: two panelists may share a role, and a model too
        own = [v for v in votes if v.panelist == index]
        errors = [v.error for v in own if v.aggregate is None]
        panelists.append(Measure(name=judge.role, kind=f"{judge.provider}/{judge.model}", asked=len(own),
                                 unscored=len(errors), first_error=next(iter(errors), None)))
    dead = _name_dead_judges([m for m in panelists if m.unscored])
    unjudged = sum(any(v.insufficient_evidence for v in question) for question in judged)
    exit_if_lost(unjudged, len(judged) - unjudged, "question(s) got no verdict", path)
    if dead:
        sys.exit(EXIT_FAILURE)
    if lost := sum(m.unscored for m in panelists):
        print(f"Warning: {lost} of {len(votes)} panel vote(s) lost; every question kept its quorum; "
              f"the result is in {path}", file=sys.stderr)


def exit_if_lost(lost: int, kept: int, what: str, path: Path | None) -> None:
    """Exit 1 when ``lost`` calls were lost and ``kept`` gave a result, with one line on stderr.

    ``what`` ends the line (``comparison(s) failed``); ``path`` is the saved report it names, None for a report
    that was only printed."""
    if lost:
        exit_if_calls_failed(f"{lost} of {lost + kept} {what}" if kept else f"all {lost} {what}", path)


def pairwise_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` comparisons of an :class:`~dokimi.eval.pairwise.ArmPairwiseReport`."""
    return len(report.errors), sum(len(by_q) for by_q in report.verdicts.values())


def checklist_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` points of a :class:`~dokimi.eval.checklist.ChecklistReport`: a point with no usable reply is lost."""
    points = sum(len(vs) for by_arm in report.verdicts.values() for vs in by_arm.values())
    lost = sum(row["unparsed"] for row in report.summary()["arms"].values())
    return lost, points - lost


def wording_calls(report: Any) -> tuple[int, int]:
    """``(lost, kept)`` pairs of a :class:`~dokimi.eval.judge_wording.WordingReport`, over all its conditions."""
    return (sum(len(r.errors) for r in report.reports.values()),
            sum(len(r.scored) for r in report.reports.values()))
