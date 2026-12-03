# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo report` and `repo compare`, kept out of commands/repo_run.py, which is at its size cap."""

from __future__ import annotations

import argparse
from pathlib import Path

from dokimi.utils import InputError


def cmd_repo_report(args: argparse.Namespace) -> None:
    """Per (task, arm, model): gated success, grader failures, missing cells, cost, turns; or the replay hits."""
    from dokimi.repos.report import CellFileError, format_hits, format_report, load_hits, summarize

    batch_dir = Path(args.batch_dir)
    if not batch_dir.is_dir():
        raise InputError(f"not a directory: {batch_dir}")
    try:
        if args.hits:
            found = load_hits(batch_dir)
            _print_leaf(args, "repo report", found, format_hits)
            return
        summary = summarize(batch_dir)
    except CellFileError as exc:  # a cell file that is not the JSON repo run wrote: an input refusal
        raise InputError(str(exc)) from exc
    _print_leaf(args, "repo report", summary, format_report)


def _print_leaf(args: argparse.Namespace, kind: str, data, text_of) -> None:
    """The leaf's ``--json`` document (its payload under ``data``) or, without ``--json``, ``text_of(data)``
    (built only when printed, as before the envelope)."""
    if args.json:
        from dokimi import cli_output

        cli_output.emit_leaf(kind, data)
    else:
        print(text_of(data))


def cmd_repo_compare(args: argparse.Namespace) -> None:
    """Per (treatment, model, measure): per-task deltas against the baseline, 95% CI, sign-flip p; ``--ledger``
    adds one verdict per guidance rule."""
    from dokimi.repos.compare import CompareError, compare, format_compare
    from dokimi.repos.ledger import LedgerError, evaluate, format_ledger, load_ledger
    from dokimi.repos.report import CellFileError

    dirs = [Path(d) for d in args.batch_dirs]
    for d in dirs:
        if not d.is_dir():
            raise InputError(f"not a directory: {d}")
    arms = [a for spec in args.arm for a in spec.split(",") if a] if args.arm else None
    try:
        summary = compare(dirs, args.baseline, arms, args.model, tuple(args.metric or ()),
                          pass_k=args.pass_k, path_stability=args.path_stability, tasks=args.task)
        if args.ledger is not None:
            summary["ledger"] = evaluate(load_ledger(Path(args.ledger)), dirs, args.baseline, args.model,
                                         ledger_name=args.ledger)
    except (CompareError, CellFileError, LedgerError) as exc:  # an unusable baseline, arm, metric, cell or ledger
        raise InputError(str(exc)) from exc
    if args.json:
        from dokimi import cli_output

        cli_output.emit_leaf("repo compare", summary)
        return
    text = format_compare(summary)
    if "ledger" in summary:
        text += "\n\n" + format_ledger(summary["ledger"])
    print(text)
