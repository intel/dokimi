# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The run directory of ``skill routing``, ``catalog routing`` and ``skill sensitivity`` (#94 R2, R-16;
docs/run-directories.md, `skill routing`, `catalog routing` and `skill sensitivity`).

With ``--out-dir DIR`` the leaf runs in that run directory, opened through
:func:`dokimi.commands.datagen_rundir.leaf_run` once the field and the queries are read: one cell, the
leaf over the skill (the catalog root for ``catalog routing``) with its model, and the result as
``routing.v1.json`` or ``skill_sensitivity.v1.json``. A ``--max-usd`` stop that kept a partial result ends
the run ``incomplete`` with its reason and exits as before.
"""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from dokimi.commands.datagen_rundir import LeafRun, copy_artifact, leaf_run, refuse_out_dir

#: The partial reasons that are a budget stop (novelty_routing_report.partial_exit_code: exit 3).
_BUDGET_REASONS = ("spend_cap", "call_cap", "no_price")
#: A routing measurement is a report: no gate reads it into a verdict.
NO_VERDICT = "report only, no verdict"


def refuse_run_files(args: argparse.Namespace) -> None:
    """With --out-dir, before the field is read: the directory is new or empty and --out is a copy a save can
    write outside every run directory (docs/run-directories.md)."""
    if args.out_dir is not None:
        refuse_out_dir(Path(args.out_dir), args.out)


def copy_out(args: argparse.Namespace, kind: str, saved: Path) -> None:
    """With --out-dir and --out, the copy of the finished result, written once the run has ended."""
    if args.out_dir is not None and args.out:
        copy_artifact(kind, saved, Path(args.out))


def routing_detail(payload: dict) -> str:
    """What a finished ``skill routing`` result says, for its cell: the lexical floor and the model's rate."""
    detail = f"lexical recall@1 {payload['lexical']['recall_at_1']}"
    if "model" in payload:
        detail += f", model selection rate {payload['model']['selection_rate']}"
    return detail


def model_ref(args: argparse.Namespace) -> str | None:
    """The cell's model, ``PROVIDER/MODEL``, or None for a run without ``--model`` (the lexical floor only)."""
    return f"{args.provider}/{args.model}" if args.model else None


def settings(args: argparse.Namespace) -> dict[str, Any]:
    """The arguments beside the field and the queries that change a routing result."""
    return {"seed": args.seed, "repeats": args.repeats, "max_tokens": args.max_tokens}


def cards(candidates: list) -> list[list[str]]:
    """The cards the selector sees (name, description): what a plan pins a field by."""
    return [[c.name, c.description] for c in candidates]


class RoutingRun:
    """The one cell of a routing leaf in its run directory, and the budget stop its result recorded."""

    def __init__(self, leaf: LeafRun) -> None:
        self.leaf = leaf
        self.budget_stop: tuple[str, str] | None = None  # (reason, message) of a cap that cut the result short

    def path(self, kind: str) -> Path:
        """The run's file of ``kind``, listed in run.json once it is there."""
        return self.leaf.path(kind)

    def saved(self, payload: dict, detail: str, failed: str) -> None:
        """Record the cell once ``payload`` is saved: ``inconclusive`` for a finished result (``detail`` its
        numbers); ``infra_error`` when the leaf exits 1 for failed calls (``failed`` says so, ``""`` when it does
        not), also with a cap stop, or for a permanent provider error; a budget stop alone leaves it ``not_run`` and
        is raised when the leaf exits (:func:`routing_run`)."""
        partial = payload.get("partial")
        if failed:
            self.leaf.record("infra_error", failed + (f"; {partial['message']}" if partial is not None else ""))
        elif partial is not None and partial["reason"] in _BUDGET_REASONS:
            self.budget_stop = (partial["reason"], partial["message"])
        elif partial is not None:
            self.leaf.record("infra_error", f"{partial['message']}: {partial['calls_done']} of "
                                            f"{partial['calls_planned']} model calls made")
        else:
            self.leaf.record("inconclusive", f"{detail}; {NO_VERDICT}")


@contextlib.contextmanager
def routing_run(args: argparse.Namespace, *, leaf: str, task: str, inputs: dict[str, Any],
                extra: dict[str, Any] | None = None) -> Iterator[RoutingRun | None]:
    """The run directory of --out-dir around the leaf's calls and its save, or None without --out-dir.

    ``inputs`` are the field and the queries by flag, pinned by their content; ``extra`` the leaf's own
    settings beside :func:`settings`. The exit of a budget stop :meth:`RoutingRun.saved` recorded goes on once
    run.json says ``incomplete`` with its reason (docs/run-directories.md). A cap the provider cannot enforce is
    refused before the directory is made, as the selector client would refuse it on a plain run."""
    from dokimi.novelty import cost
    from dokimi.novelty.client import SpendCapReached

    if args.out_dir is not None and args.model:
        cost.spend_cap(args, args.provider)  # the --max-usd refusal of a CLI login: exit 2, no directory left
    stopped: SystemExit | None = None
    try:
        with leaf_run(args, leaf=leaf, model=model_ref(args), task=task, inputs=inputs,
                      settings={**settings(args), **(extra or {})}, harness=leaf) as run:
            if run is None:
                yield None
                return
            routing = RoutingRun(run)
            try:
                yield routing
            except SystemExit as exc:  # the leaf's exit 3 (or 1) after it saved a partial result
                if routing.budget_stop is None:
                    raise
                stopped = exc
                reason, message = routing.budget_stop
                raise SpendCapReached(message, reason=reason) from exc
    except SpendCapReached:
        if stopped is None:
            raise
        raise stopped from None
