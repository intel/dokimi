# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`dokimi trace graph`: the ordered steps of runs, and a paired gate on them. No LLM call.

    dokimi trace graph shape RUN/events.jsonl ... [--json]
    dokimi trace graph gate MANIFEST.json --baseline ARM [--candidate ARM ...] [--margin 0.10] [--json]

A manifest is a JSON list of runs, ``{"task", "arm", "reward", "events"}``; ``events`` is the run's
``events.jsonl``, relative to the manifest's directory.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, NoReturn

from dokimi import cli_output
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError


def register(trace_sub, positive_int) -> None:
    graph_p = trace_sub.add_parser(
        "graph",
        help="The ordered steps of a run (checkout, install, build, test, ...) and a paired gate on them.",
    )
    graph_sub = graph_p.add_subparsers(dest="graph_cmd", required=True)

    shape_p = graph_sub.add_parser("shape", help="Path, hops and loops of each run's events.jsonl.")
    shape_p.add_argument("events", nargs="+", help="events.jsonl files (normalized repo-run traces)")
    shape_p.add_argument("--json", action="store_true", help="Print the shapes as JSON")
    shape_p.set_defaults(func=cmd_trace_graph_shape, emits_cli_output=True, cli_kind="trace graph shape")

    gate_p = graph_sub.add_parser(
        "gate",
        help="Does a candidate arm take fewer steps than the baseline, keep the steps the tasks need, "
        "and hold reward? Paired by task, bootstrap over tasks.",
    )
    gate_p.add_argument("manifest", help="JSON list of runs: task, arm, reward, events")
    gate_p.add_argument("--baseline", required=True, help="The arm the requirements and the comparison use")
    gate_p.add_argument("--candidate", action="append", default=None,
                        help="An arm to compare with the baseline (repeatable, defaults to every other arm except the control)")
    gate_p.add_argument("--margin", type=float, default=0.10, help="Largest reward drop allowed (CI lower bound)")
    gate_p.add_argument("--must-margin", type=float, default=0.05,
                        help="Largest drop allowed in the share of runs keeping required steps or order")
    gate_p.add_argument("--pass-at", type=float, default=1.0, help="Reward at which a run counts as passing")
    gate_p.add_argument("--optional", default=None,
                        help="Comma-separated labels excluded from inference unless named in --require "
                             "(default: load_skill,read,search,...)")
    gate_p.add_argument("--require", default="test",
                        help="Comma-separated policy steps every task needs when the baseline has them "
                             "(default: test; pass --require '' to drop the policy)")
    gate_p.add_argument("--boot", type=positive_int, default=10_000, help="Bootstrap resamples")
    gate_p.add_argument("--json", action="store_true", help="Print the gate result as JSON")
    gate_p.set_defaults(func=cmd_trace_graph_gate, emits_cli_output=True, cli_kind="trace graph gate")


def _fail(message: str) -> NoReturn:
    raise InputError(message)


def _read_events(path: Path) -> list[dict[str, Any]]:
    """The events of one events.jsonl, strictly: a line that is not a JSON object refuses the file.

    A dropped line would change the graph without a word, so the file is refused with the line that broke it.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        _fail(f"{path}: cannot read ({exc.strerror or exc})")
    except UnicodeDecodeError as exc:
        _fail(f"{path}: not UTF-8 ({exc.reason} at byte {exc.start})")
    events: list[dict[str, Any]] = []
    for number, line in enumerate(text.split("\n"), 1):  # JSONL is split on \n only; splitlines also cuts U+2028
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:  # JSONDecodeError, or an integer past the digit limit
            _fail(f"{path}: line {number} is not JSON ({getattr(exc, 'msg', exc)})")
        except RecursionError:
            _fail(f"{path}: line {number} is nested too deeply to parse")
        if not isinstance(rec, dict):
            _fail(f"{path}: line {number} is not a JSON object")
        events.append(rec)
    if not events:
        _fail(f"{path}: no events (empty file: the run logged nothing)")
    return events


def cmd_trace_graph_shape(args: argparse.Namespace) -> None:
    from dokimi.repos.trace_path import shape

    rows: list[dict[str, Any]] = []
    for name in args.events:
        path = Path(name)
        if not path.is_file():
            _fail(f"{name}: not a file")
        row = {"events": name, **shape(_read_events(path))}
        rows.append(row)
    if args.json:
        cli_output.emit_leaf("trace graph shape", rows)
        return
    for row in rows:
        print(f"{row['events']}: hops {row['hops']}, loops {row['loops']}, steps {row['steps']}")
        print(f"  {' > '.join(row['path']) or '(no steps)'}")


def load_manifest(manifest: Path) -> list[dict[str, Any]]:
    from dokimi.repos.trace_path import trace_path

    from dokimi.files import read_json_input

    rows = read_json_input(manifest)
    if not isinstance(rows, list):
        _fail(f"{manifest}: expected a JSON list of runs")
    out: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not {"task", "arm", "reward", "events"} <= row.keys():
            _fail(f"{manifest}: run {i} needs task, arm, reward and events")
        task, arm = _manifest_identifiers(row, manifest, i)
        events_path = manifest.parent / str(row["events"])
        if not events_path.is_file():
            _fail(f"{manifest}: run {i}: {events_path} not found")
        raw = row["reward"]
        try:
            if isinstance(raw, bool):
                raise ValueError("a boolean is not a reward")
            reward = float(raw)
        except (TypeError, ValueError, OverflowError):  # an int too large for a float is OverflowError
            _fail(f"{manifest}: run {i}: reward {raw!r} is not a number")
        if not math.isfinite(reward):
            _fail(f"{manifest}: run {i}: reward {raw!r} is not a finite number")
        out.append({"task": task, "arm": arm, "reward": reward,
                    "path": trace_path(_read_events(events_path)), "events": str(row["events"])})
    return out


def _manifest_identifiers(row: dict[str, Any], manifest: Path, index: int) -> tuple[str, str]:
    task, arm = row["task"], row["arm"]
    if not isinstance(task, str):
        _fail(f"{manifest}: run {index}: task must be a string")
    if not isinstance(arm, str):
        _fail(f"{manifest}: run {index}: arm must be a string")
    return task, arm


def _gate_candidates(args: argparse.Namespace, runs: list[dict[str, Any]]) -> list[str]:
    """The candidate arms to gate against the baseline; refuses an arm pairing that cannot be compared."""
    from dokimi.gate.trace_gate import CONTROL_ARM

    if args.baseline == CONTROL_ARM:
        _fail(f"{CONTROL_ARM!r} is the control arm and cannot be the baseline")
    if args.baseline not in {r["arm"] for r in runs}:
        _fail(f"no run of baseline arm {args.baseline!r}")
    if args.baseline in (args.candidate or []):
        _fail(f"candidate {args.baseline!r} is the baseline: nothing to compare")
    if CONTROL_ARM in (args.candidate or []):
        _fail(f"{CONTROL_ARM!r} is the control arm and cannot be a candidate")
    # the control arm is excluded from candidate comparisons
    arms = sorted({r["arm"] for r in runs} - {args.baseline, CONTROL_ARM})
    candidates = args.candidate or arms
    if not candidates:
        _fail(f"{args.manifest}: no candidate arm to compare with {args.baseline!r} (pass --candidate or add a run)")
    return candidates


def _labels(value: str) -> frozenset[str]:
    return frozenset(label for entry in value.split(",") if (label := entry.strip()))


def cmd_trace_graph_gate(args: argparse.Namespace) -> None:
    from dokimi.gate.trace_gate import DEFAULT_OPTIONAL, gate

    for option, margin in (("--margin", args.margin), ("--must-margin", args.must_margin)):
        if not math.isfinite(margin):
            _fail(f"{option} must be finite")
    manifest = Path(args.manifest)
    if not manifest.is_file():
        _fail(f"{args.manifest}: not a file")
    runs = load_manifest(manifest)
    candidates = _gate_candidates(args, runs)
    always = _labels(args.require)
    optional = _labels(args.optional) if args.optional is not None else DEFAULT_OPTIONAL
    results = []
    for cand in candidates:
        try:
            results.append(gate(runs, args.baseline, cand, margin=args.margin, must_margin=args.must_margin,
                                n_resamples=args.boot, pass_at=args.pass_at, optional=optional, always=always))
        except ValueError as exc:
            _fail(str(exc))
    if args.json:
        verdict = "accept" if all(r["accept"] for r in results) else "reject"
        cli_output.emit_leaf("trace graph gate", results, verdict=verdict)
    else:
        for res in results:
            _print_gate(res)
    if any(not r["accept"] for r in results):
        raise SystemExit(EXIT_FAILURE)


def _print_gate(res: dict[str, Any]) -> None:
    verdict = "ACCEPT" if res["accept"] else "REJECT"
    print(f"{verdict}: {res['candidate']} vs {res['baseline']} ({res['tasks']} tasks, paired)")
    for step, tasks in res["policy_step_missing_tasks"].items():
        if step in res["unapplied_policy_steps"]:
            print(f"  warning: --require labels matched no paired task: {step} ({', '.join(tasks)})")
        else:
            print(f"  warning: --require {step} does not apply to: {', '.join(tasks)}")
    for name, check in res["checks"].items():
        mark = "ok  " if check["ok"] else "FAIL"
        if name == "excess_shorter":
            print(f"  {mark} {name:16} excess delta {check['delta']:+.3f} "
                  f"CI [{check['ci'][0]:+.3f}, {check['ci'][1]:+.3f}] (need < 0)")
        else:
            print(f"  {mark} {name:16} delta {check['delta']:+.3f} CI [{check['ci'][0]:+.3f}, "
                  f"{check['ci'][1]:+.3f}] (lower bound >= {check['floor']:+.2f})")
    hops = res["deltas"]["hops"]
    print(f"  info hops delta {hops['mean']:+.3f} CI [{hops['ci'][0]:+.3f}, {hops['ci'][1]:+.3f}]")
