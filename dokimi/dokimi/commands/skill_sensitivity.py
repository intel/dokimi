# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill sensitivity SKILL`: which sentence of the description moves selection (one-sentence ablation proxy)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, Any

from dokimi.commands.novelty import default_dir
from dokimi.commands.novelty_routing_inputs import checked_out_path, load_routing_field
from dokimi.commands.novelty_routing_report import (
    field_record,
    no_competitors_conflict,
    no_queries_reason,
    print_cost,
    routing_queries,
    save_result,
    stop_if_partial,
    stop_partial,
)
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.commands.routing_rundir import RoutingRun


def cmd_skill_sensitivity(args: argparse.Namespace) -> None:
    """`skill sensitivity`, and with --json its cli_output.v1 document (the human output then goes to stderr)."""
    if not getattr(args, "json", False):
        _sensitivity(args, {})
        return
    from dokimi import cli_output

    state: dict = {}
    try:
        with cli_output.quiet_stdout():
            _sensitivity(args, state)
    except SystemExit as stop:
        _emit(args, state, stop)
        raise
    except Exception as exc:
        if "selector" in state:
            cost = cli_output.cost_from_spend(state["selector"].spend(), cap_usd=args.max_usd)
            if cost["calls"]:
                cli_output.emit(cli_output.write_failure_document(
                    "skill sensitivity", exc, cost, help_argv=cli_output.input_help_argv(args),
                    subjects=[{"subject": args.artifact, "verdict": None}]))
        raise
    _emit(args, state, None)


def _emit(args: argparse.Namespace, state: dict, stop: SystemExit | None) -> None:
    """The document: the estimate under --dry-run, the saved result (complete, or the stop that kept it)."""
    from dokimi import cli_output

    if "estimate" in state:
        cli_output.emit_estimate("skill sensitivity", {"dry_run": True, "estimate": state["estimate"]},
                                 cap_usd=args.max_usd)
    elif "payload" in state:
        payload = state["payload"]
        cost = cli_output.cost_from_spend(state["selector"].spend(), cap_usd=args.max_usd)
        fields: dict[str, Any] = {"cost": cost, "artifacts": {"out": str(state["out"])}}
        if stop is not None and payload.get("status") == "failed" and getattr(stop, "code", None) != 3:
            # every selector call failed: as the file says (a budget stop keeps its budget_stopped status)
            cli_output.emit(cli_output.envelope("skill sensitivity", run_id=cli_output.current_run_id(),
                                                status="failed", reason=str(stop), data=payload,
                                                subjects=[{"subject": args.artifact, "verdict": None}], **fields))
        elif stop is None:
            cli_output.emit_leaf("skill sensitivity", payload, subjects=[{"subject": args.artifact, "verdict": None}],
                                 **fields)
        else:
            cli_output.emit(cli_output.stop_document("skill sensitivity", payload, stop,
                                                     limit_code=cli_output.limit_code_of(payload),
                                                     subjects=[{"subject": args.artifact, "verdict": None}], **fields))


def _sensitivity(args: argparse.Namespace, state: dict) -> None:
    from dokimi.commands.routing_rundir import refuse_run_files
    from dokimi.novelty.routing import check_field, tokenize
    from dokimi.novelty.sensitivity import arm_plan

    refuse_run_files(args)
    if not args.model:
        raise InputError("--model is required: sentence sensitivity is the model's choice from the cards")
    gold, body, competitors, left_out, conflicts = load_routing_field(args)
    if not competitors and conflicts:
        raise InputError(no_competitors_conflict(args, conflicts))
    check_field(gold, competitors)
    queries, self_derived, queries_source = routing_queries(args, body)
    if not any(tokenize(query) for query in queries):
        raise InputError(f"no usable queries: {no_queries_reason(args, queries, self_derived)}. "
                         "Pass --queries with requests a user would write")
    plan = arm_plan(gold, competitors)
    if args.estimate_only:
        state["estimate"] = _print_estimate(args, plan, queries)
        return
    from dokimi.commands.routing_rundir import cards, copy_out, routing_run

    inputs = {"SKILL": cards([gold]), "--competitors": cards(competitors), "--queries": queries}
    with routing_run(args, leaf="skill sensitivity", task=gold.name, inputs=inputs) as run:
        _measure(args, state, run, gold, competitors, left_out, queries, queries_source, len(plan[0][1]))
    copy_out(args, "skill_sensitivity", state["out"])


def _measure(args: argparse.Namespace, state: dict, run: RoutingRun | None, gold: Any, competitors: list,
             left_out: list[str], queries: list[str], queries_source: str | None, n_candidates: int) -> None:
    """Every sentence arm and the baseline, saved in the run directory, ``--out`` or the default path."""
    from dokimi.novelty import cost
    from dokimi.novelty.client import roll_up_cost
    from dokimi.novelty.sensitivity import run_sensitivity

    if run is not None:
        out = run.path("skill_sensitivity")
    else:
        out = checked_out_path(args.out, "skill sensitivity",
                               default=str(default_dir(args.artifact) / "sensitivity.json"))
        out.parent.mkdir(parents=True, exist_ok=True)
    selector = cost.client(args.model, args.provider, "selector", args)
    state["selector"] = selector
    result = run_sensitivity(gold, competitors, queries, client=selector, seed=args.seed,
                             repeats=args.repeats)
    baseline = result["baseline"]
    failed = bool(baseline["n_failed"] and baseline["selection_rate"] is None) or any(
        row["n_queries"] == 0 and (baseline["n_failed"] or row["n_failed"])
        for row in result["sentences"]
    )
    lost = _lost_calls_note(result)
    payload = {
        "artifact": args.artifact,
        # the rates leave the failed calls out: not a finished measurement, as in skill routing
        "status": "failed" if failed else "partial" if lost else "ok",
        "n_candidates": n_candidates,
        "queries_source": queries_source,
        "field": field_record(args, competitors, left_out, gold=gold),
        "sensitivity": result,
        "cost": roll_up_cost([selector]),
    }
    out = save_result(payload, out, result, kind="skill_sensitivity")
    state.update(payload=payload, out=out)
    if run is not None:
        rate = baseline["selection_rate"]
        run.saved(payload, f"baseline selection rate {rate}, {result['n_sentences']} sentence(s)",
                  "model call failures left no shared queries for a measurement" if failed else lost)
    # A failed model call is a runtime failure (exit 1) even when the cap stopped the run too, as in skill routing.
    stop_if_partial(payload, out, lambda: _print_summary(result, payload["cost"]), lost)
    if failed:
        _print_summary(result, payload["cost"])
        raise SystemExit(f"Model call failures left no shared queries for a measurement. "
                         f"The result is in {out}")
    print(f"OK Saved sentence sensitivity: {out}")
    _print_summary(result, payload["cost"])
    if lost:
        stop_partial(f"{lost}; the result is in {out}, so this exits 1", "failed_calls", path=out)


def _print_estimate(args: argparse.Namespace, plan: list, queries: list[str]) -> dict:
    """The calls and list-price USD of the run, as JSON; nothing is sent. Returns the estimate."""
    from dokimi.commands.novelty_routing_report import estimate_routing_usd
    from dokimi.novelty.routing_estimate import selection_prompt_tokens

    usd: float | None = 0.0
    for _label, field in plan:
        arm_usd = estimate_routing_usd(args.model, args.provider, selection_prompt_tokens(field, queries),
                                       args.repeats)
        usd = None if arm_usd is None or usd is None else round(usd + arm_usd, 6)
    estimate = {"estimate_only": True, "artifact": args.artifact, "model": args.model,
                "provider": args.provider, "arms": len(plan), "n_queries": len(queries),
                "repeats": args.repeats, "n_calls": len(plan) * len(queries) * args.repeats,
                "expected_usd": usd}
    print(json.dumps(estimate, indent=2))
    print("Estimate only, nothing was measured. One arm per sentence of the description plus the baseline; "
          "each arm sends every query once per repeat.", file=sys.stderr)
    if usd is None:
        print(f"expected_usd is null: {args.model} has no list price in the litellm price map", file=sys.stderr)
    return estimate


def _print_summary(result: dict, cost: dict) -> None:
    """One line per sentence: its delta with the interval (``[open]`` when every query moved alike), then the sentence."""
    from dokimi.novelty.sensitivity import MIN_QUERIES_SIGNIFICANT, MIN_QUERIES_ZERO_WIDTH

    base = result["baseline"]
    rate = base["selection_rate"] if base["selection_rate"] is not None else "not measured"
    print(f"baseline selection rate {rate} over {result['n_queries']} queries "
          f"x {result['repeats']} repeat(s); {result['n_sentences']} sentence(s)")
    _warn_failed_calls("baseline", base)
    for row in result["sentences"]:
        _warn_failed_calls(f"sentence {row['index']}", row)
        if row["delta"] is None:
            flag = "no shared queries"
        else:
            ends = "[open]" if row["ci_low"] is None else f"[{row['ci_low']:+.3f}, {row['ci_high']:+.3f}]"
            flag = f"{row['delta']:+.3f} {ends}" + ("  *" if row["significant"] else "")
        print(f"  {row['index']:>2}  {flag:<34} {row['sentence'][:80]}")
    if result["largest"]:
        print(f"largest effects (by |delta|): sentences {', '.join(str(i) for i in result['largest'])}; "
              f"* = significant: the interval excludes 0 on {MIN_QUERIES_SIGNIFICANT}+ queries, or, with [open] "
              f"ends, all {MIN_QUERIES_ZERO_WIDTH}+ queries moved the same way")
    print(result["note"], file=sys.stderr)
    print_cost(cost)


def _lost_calls_note(result: dict) -> str:
    """``N of M model call(s) failed`` over the baseline and every ablation that ran, or ``""`` when none did."""
    arms = [result["baseline"], *result["sentences"]]
    n_failed = sum(arm["n_failed"] for arm in arms)
    return f"{n_failed} of {sum(arm['n_calls'] for arm in arms)} model call(s) failed" if n_failed else ""


def _warn_failed_calls(label: str, arm: dict) -> None:
    if arm["n_failed"]:
        error = arm["errors"][0]["error"]
        print(f"WARNING: {label} lost {arm['n_failed']} of {arm['n_calls']} calls ({error})",
              file=sys.stderr)
