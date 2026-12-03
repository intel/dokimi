# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval coverage``: coverage and relevance of an eval set against a frozen need graph (#331)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.utils import InputError

METRICS = ("weighted", "core_rare_critical", "rare_critical")


def _floor(value: str) -> tuple[str, float]:
    metric, sep, number = value.rpartition("=")
    metric = metric if sep else "weighted"
    if metric not in METRICS:
        raise argparse.ArgumentTypeError(f"metric must be one of {', '.join(METRICS)}, got {metric!r}")
    try:
        floor = float(number)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {number!r}") from None
    if not 0.0 <= floor <= 1.0:
        raise argparse.ArgumentTypeError(f"must lie in 0-1, got {floor}")
    return metric, floor


def _below(report: dict, floors: list[tuple[str, float]]) -> list[str]:
    from dokimi.eval_coverage import exact_shares

    exact = exact_shares(report)
    out = []
    for metric, floor in floors:
        share = exact[metric]
        if share is None:  # nothing of that class in the graph: the floor cannot be met
            out.append(f"{metric} coverage n/a < {floor:.6f}")
        elif share < floor:
            out.append(f"{metric} coverage {share:.6f} < {floor:.6f}")
    return out


def _refuse_out_over_input(args: argparse.Namespace, root: Path, task_dirs: list[Path]) -> None:
    """Exit 2 when ``--out`` cannot be resolved (a symlink loop) or would overwrite an input or the sibling."""
    from dokimi.eval_coverage import input_files

    try:
        # save_artifact also removes <out>.rejected after a valid save, so that sibling is an output too
        out = Path(args.out)
        outputs = (out, out.with_name(out.name + ".rejected"))
        inputs = {Path(args.graph).resolve(), *input_files(root)}
        if args.controls_report:
            inputs.add(Path(args.controls_report).resolve())
        resolved_outputs = {p.resolve() for p in outputs}
        task_dirs = [p.resolve() for p in task_dirs] if args.controls_report else []
        # Sibling removal targets the link itself; writing can target the resolved path.
        locations = resolved_outputs | {p.parent.resolve() / p.name for p in outputs}
        touches_task = any(p.is_relative_to(task) for task in task_dirs for p in locations)
        # save_artifact can update a hard-linked file in place through an outside alias.
        linked_output = bool(task_dirs) and any(p.is_file() and p.stat().st_nlink > 1 for p in resolved_outputs)
        clobbers = bool(resolved_outputs & inputs)
    except (OSError, RuntimeError, ValueError) as exc:  # a symlink loop: Python 3.11/3.12 raise RuntimeError
        print(f"Error: cannot resolve {args.out}: {exc}", file=sys.stderr)
        sys.exit(EXIT_USAGE)
    if touches_task:
        raise InputError("--out must be outside the task directories when using --controls-report")
    if linked_output:
        raise InputError("--out and its rejected sibling must not be hard-linked when using --controls-report")
    if clobbers:
        raise InputError(f"--out would overwrite an input file: {args.out}")


def _controlled(evals, root: Path, path: str):
    from dokimi.agent_run.controls import source_summary, task_control_digest
    from dokimi.artifacts import load_artifact

    try:
        data = load_artifact("eval_controls", Path(path))
        passed: dict[str, dict[str, dict]] = {}
        for row in data["tasks"]:
            if row["status"] == "PASS" and "task_digest" in row:
                passed.setdefault(row["task"], {})[row["task_digest"]] = row
        approved = []
        matched = {}
        for entry in evals:
            if entry.source != "task":
                continue
            task = (root / entry.id).resolve(strict=True)
            evidence = passed.get(task.name)
            if evidence is None:
                continue
            row = evidence.get(task_control_digest(task))
            if row is not None:
                approved.append(entry)
                matched[task] = row
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot validate controls report: {exc}") from exc
    return approved, {"record": path, "excluded": len(evals) - len(approved), **source_summary(list(matched.values()))}


def _measure(args: argparse.Namespace) -> dict:
    from dokimi.eval_coverage import coverage_report, load_graph, read_labels

    root = Path(args.evals)
    try:
        present = root.exists()
    except OSError as exc:  # an evals directory this user cannot stat
        raise InputError(f"cannot read {root}: {exc.strerror or exc}") from exc
    if not present:
        raise InputError(f"{root} does not exist")
    try:
        graph = load_graph(Path(args.graph))
        evals = read_labels(root)
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if not evals:
        raise InputError(f"no evals.json rows or tasks under {root}")
    if args.out:
        _refuse_out_over_input(args, root, [root / e.id for e in evals if e.source == "task"])
    label_catalog = evals
    controls = None
    if args.controls_report:
        evals, controls = _controlled(evals, root, args.controls_report)
    report = coverage_report(graph, evals, str(root), label_catalog=label_catalog)
    if controls is not None:
        report["controls"] = controls
    return report


def _write(report: dict, out: str) -> dict:
    from dokimi.artifacts import save_artifact

    try:
        return save_artifact("eval_coverage", report, Path(out))
    except OSError as exc:
        print(f"Error: cannot write {out}: {exc.strerror or exc}", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def cmd_eval_coverage(args: argparse.Namespace) -> None:
    """Print the report; exit 2 on an unreadable input or a bad ``needs`` label, 1 under a floor."""
    from dokimi.cli_output import emit_leaf
    from dokimi.eval_coverage import render_markdown

    report = _measure(args)
    if args.out:
        report = _write(report, args.out)
    if not args.json:
        print(render_markdown(report))
    if report["problems"]:
        raise InputError(f"{len(report['problems'])} problem(s) with the evals' needs labels")
    floors = args.min or ([("weighted", 0.7)] if args.controls_report else [])
    failed = _below(report, floors)
    if args.json:
        emit_leaf("eval coverage", report, verdict="fail" if failed else "pass")
    if failed:
        print("FAIL: " + "; ".join(failed), file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def register(eval_sub) -> None:
    """Add ``eval coverage`` to the ``eval`` group."""
    p = eval_sub.add_parser(
        "coverage",
        help="Coverage of a frozen need graph by an eval set's `needs` labels (no model call)",
    )
    p.add_argument("evals", help="evals.json, a skill directory (evals/evals.json) or a tasks root")
    p.add_argument("--graph", required=True,
                   help="need_graph.v1 file (a novelty need graph is valid as written)")
    p.add_argument("--out", default=None, help="Write the eval_coverage.v1 artifact here")
    p.add_argument("--min", type=_floor, action="append", metavar="[METRIC=]X",
                   help="Exit 1 when a coverage figure is below X (0-1) or n/a (the graph has no "
                        "node of that class); METRIC is weighted (default), core_rare_critical or "
                        "rare_critical. Repeatable")
    cli_flags.add(p, "usage_evidence", "--controls-report", help="Count only tasks whose matching checker passed both controls (weighted floor: 0.7 by default)")
    p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=cmd_eval_coverage, emits_cli_output=True, cli_kind="eval coverage")
