# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill routing` and `catalog routing`: can a skill be selected against its competitors?

`dokimi.commands.routing_parser` registers both leaves; the field and the queries are read in
`novelty_routing_inputs`, the result is saved and printed in `novelty_routing_report`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from dokimi.commands.novelty import default_dir
from dokimi.commands.novelty_routing_inputs import checked_out_path, load_all_vs_all_field, load_routing_field
from dokimi.commands.novelty_routing_report import (
    check_all_vs_all_args,
    check_all_vs_all_field,
    drop_queries_left_out,
    exit_partial_all_vs_all,
    field_record,
    no_competitors_conflict,
    no_queries_reason,
    print_all_vs_all_estimate,
    print_all_vs_all_summary,
    print_routing_estimate,
    print_routing_summary,
    refuse_estimate_without_queries,
    routing_queries,
    save_result,
    stop_if_partial,
    stop_partial,
    warn_blind_skills,
)
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.commands.routing_rundir import RoutingRun
    from dokimi.novelty.all_vs_all import Acceptable


def _cmd_routing_all_vs_all(args: argparse.Namespace) -> tuple[dict, Path, None] | None:
    """Every skill in the field is the gold in turn: confusion matrix and attractors."""
    from dokimi.novelty.all_vs_all import check_acceptable, load_queries_with_acceptable

    check_all_vs_all_args(args)
    left_out: list[str] = []
    dropped: dict[str, set[str]] = {}
    conflicts: dict[str, list[str]] = {}
    unloaded: dict[str, str] = {}
    field = load_all_vs_all_field(args, left_out, dropped, conflicts, unloaded)
    try:
        queries_by_skill, acceptable = load_queries_with_acceptable(args.queries_by_skill)
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read the queries: {exc}") from exc
    check_all_vs_all_field(args, field, dropped, conflicts)
    queries_by_skill, dropped_queries = drop_queries_left_out(queries_by_skill, field, dropped,
                                                              unloaded)
    check_acceptable([c.name for c in field], queries_by_skill, acceptable)
    if args.estimate_only:
        args.estimate_doc = print_all_vs_all_estimate(args, field, queries_by_skill)  # --json reads it
        return None
    from dokimi.commands.routing_rundir import cards, copy_out, routing_run

    inputs = {"ROOT": cards(field), "--queries-by-skill": {"queries": queries_by_skill, "acceptable": acceptable}}
    with routing_run(args, leaf="catalog routing", task=args.catalog, inputs=inputs) as run:
        done = _measure_all_vs_all(args, run, field, queries_by_skill, acceptable, left_out, dropped_queries)
    copy_out(args, "routing", done[1])
    return done


def _measure_all_vs_all(args: argparse.Namespace, run: RoutingRun | None, field: list,
                        queries_by_skill: dict[str, list[str]], acceptable: Acceptable, left_out: list[str],
                        dropped_queries: list[dict]) -> tuple[dict, Path, None]:
    """Every skill of ``field`` as the gold in turn, saved in the run directory or ``--out``; exits as
    :func:`_cmd_routing_all_vs_all` says."""
    from dokimi.novelty import cost
    from dokimi.novelty.all_vs_all import all_vs_all
    from dokimi.novelty.client import roll_up_cost
    from dokimi.novelty.routing import tokenize

    selector = cost.client(args.model, args.provider, "selector", args) if args.model else None
    args.cost_clients = [selector] if selector is not None else None  # --json: the cost of a stop after the calls
    if selector is not None:
        # One call per query with a content word and per repeat, each sending every card.
        calls = sum(bool(tokenize(q)) for qs in queries_by_skill.values() for q in qs)
        calls *= args.repeats
        print(
            f"all-vs-all: --model makes {calls} model calls, one per query and repeat, over "
            f"{len(field)} cards each",
            file=sys.stderr,
        )
    result = all_vs_all(field, queries_by_skill, client=selector, seed=args.seed,
                        repeats=args.repeats, acceptable=acceptable)
    without = [c.name for c in field if c.name not in queries_by_skill]
    if without:
        print(f"WARNING: {len(without)} skill(s) in the field have no queries, so they only "
              f"compete: {', '.join(sorted(without))}", file=sys.stderr)
    warn_blind_skills(result, queries_by_skill)

    model_arm = result.get("model") or {}
    failed = model_arm.get("n_failed", 0)
    sent = sum(model_arm.get("n_scored", {}).values()) + failed  # contentless ones are not sent
    if failed:
        print(f"WARNING: {failed} model call(s) failed (first error: "
              f"{model_arm['first_error']}); failed calls are left out of model-arm scoring, "
              "and a query with a failed repeat out of the repeat-noise rates", file=sys.stderr)

    out = run.path("routing") if run is not None else Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"mode": "all_vs_all", "queries_by_skill": args.queries_by_skill,
               "n_candidates": len(field), "result": result}
    payload["field"] = field_record(args, field, left_out, dropped_queries)
    if failed:  # the rates leave the failed calls out: not a finished measurement, as _mark_failed_calls says
        payload["status"] = "partial"
    if selector is not None:
        payload["cost"] = roll_up_cost([selector])
    out = save_result(payload, out, model_arm)
    if run is not None:
        run.saved(payload, f"{len(field)} skills in the field, {len(queries_by_skill)} with queries",
                  f"{failed} of {sent} model call(s) failed" if failed else "")
    summary = (result, len(field), len(queries_by_skill), model_arm, payload.get("cost"))
    try:
        # A failed model call is a runtime failure (exit 1) even when the cap stopped the run too.
        stop_if_partial(payload, out, lambda: print_all_vs_all_summary(*summary),
                        f"{failed} of {sent} model call(s) failed" if failed else "")
        if failed:
            exit_partial_all_vs_all(model_arm, payload.get("cost"), failed, sent, out)
    except SystemExit as stop:  # the result is saved: --json prints its document, then the exit stands
        raise RoutingStopped(stop, payload, out, None) from None
    print(f"OK Saved all-vs-all routing: {out}")
    print_all_vs_all_summary(*summary)
    return payload, out, None


def cmd_catalog_routing(args: argparse.Namespace) -> None:
    """`catalog routing ROOT`, and with --json its cli_output.v1 document. Report only: no verdict."""
    if not getattr(args, "json", False):
        cmd_routing(args)
        return
    from dokimi import cli_output

    stopped = failure = None
    with cli_output.quiet_stdout():
        try:
            done = cmd_routing(args)
        except RoutingStopped as stop:
            done, stopped = stop.result, stop
        except Exception as exc:  # noqa: BLE001 - re-raised below; a write after the calls keeps their cost in the document
            failure = exc
    if failure is not None:
        clients = getattr(args, "cost_clients", None)  # the calls made before the failure, if any were made
        if clients is not None:
            from dokimi.novelty.client import total_spend

            cost = cli_output.cost_from_spend(total_spend(clients), cap_usd=args.max_usd)
            cli_output.emit(cli_output.write_failure_document(
                "catalog routing", failure, cost, help_argv=cli_output.input_help_argv(args)))
        raise failure
    if done is None:  # --dry-run: the estimate, nothing measured
        cli_output.emit_estimate("catalog routing", {"dry_run": True, "estimate": args.estimate_doc},
                                 cap_usd=args.max_usd)
        return
    _emit_saved("catalog routing", args, done, stopped, subjects=None)
    if stopped is not None:
        raise stopped


def cmd_routing(args: argparse.Namespace) -> tuple[dict, Path, str | None] | None:
    """Can a skill (or each skill under a root) be selected against its competitors? Lexical floor, model on top."""
    from dokimi.commands.routing_rundir import refuse_run_files

    refuse_run_files(args)
    if args.repeats > 1 and not args.model:
        raise InputError("--reps needs --model: the lexical floor is deterministic, so repeating it measures nothing")
    from dokimi.novelty.routing import check_field

    if args.all_vs_all:
        return _cmd_routing_all_vs_all(args)
    gold, body, competitors, left_out, conflicts = load_routing_field(args)
    # Checked before the query file is read, so the message is about the real problem.
    if not competitors and conflicts:
        raise InputError(no_competitors_conflict(args, conflicts))
    check_field(gold, competitors)

    queries, self_derived, queries_source = routing_queries(args, body)
    candidates = [gold, *competitors]
    if args.estimate_only:
        refuse_estimate_without_queries(args, queries, self_derived)
        args.estimate_doc = print_routing_estimate(args, candidates, queries)  # --json reads it
        return None
    from dokimi.commands.routing_rundir import cards, copy_out, routing_run

    inputs = {"SKILL": cards([gold]), "--competitors": cards(competitors), "--queries": queries}
    with routing_run(args, leaf="skill routing", task=gold.name, inputs=inputs,
                     extra={"queries_self_derived": self_derived}) as run:
        done = _measure_routing(args, run, gold, candidates, left_out, queries, self_derived, queries_source)
    copy_out(args, "routing", done[1])
    return done


def _measure_routing(args: argparse.Namespace, run: RoutingRun | None, gold: Any, candidates: list,
                     left_out: list[str], queries: list[str], self_derived: bool,
                     queries_source: str | None) -> tuple[dict, Path, str]:
    """The lexical floor and the model arm of one skill, saved in the run directory, ``--out`` or the default
    path; exits as :func:`cmd_routing` says."""
    from dokimi.novelty import cost
    from dokimi.novelty.routing import lexical_routing, model_routing

    competitors = candidates[1:]
    lexical = dict(lexical_routing(candidates, queries, gold=0),
                   queries_self_derived=self_derived)
    if run is not None:
        out = run.path("routing")
    else:
        out = checked_out_path(args.out, "routing", default=str(default_dir(args.artifact) / "routing.json"))
        out.parent.mkdir(parents=True, exist_ok=True)
    if not lexical["n_queries_scored"]:
        _refuse_no_queries(args, queries, self_derived, out, len(candidates), queries_source)

    payload = {
        "artifact": args.artifact,
        "status": "ok",
        "n_candidates": len(candidates),
        "queries_self_derived": self_derived,
        "queries_source": queries_source,
        "field": field_record(args, competitors, left_out, gold=gold),
        "lexical": lexical,
    }
    if args.model:
        from dokimi.novelty.client import roll_up_cost

        selector = cost.client(args.model, args.provider, "selector", args)
        args.cost_clients = [selector]  # --json: the cost of a stop after the calls
        payload["model"] = dict(
            model_routing(candidates, queries, client=selector, gold=0, seed=args.seed,
                          repeats=args.repeats),
            queries_self_derived=self_derived,
        )
        payload["cost"] = roll_up_cost([selector])

    failed = _mark_failed_calls(payload)
    out = save_result(payload, out, payload.get("model", {}))
    if run is not None:
        from dokimi.commands.routing_rundir import routing_detail

        run.saved(payload, routing_detail(payload), failed)
    try:
        # A failed model call is a runtime failure (exit 1) even when the cap stopped the run too.
        stop_if_partial(payload, out,
                        lambda: print_routing_summary(payload, len(competitors), self_derived), failed)
    except SystemExit as stop:
        raise RoutingStopped(stop, payload, out, gold.name) from None
    print(f"OK Saved routing measurement: {out}")

    print_routing_summary(payload, len(competitors), self_derived)
    if failed:
        try:
            stop_partial(f"{failed}; the result, with status partial, leaves the failed calls out of the "
                         f"rates and is in {out}", "failed_calls")
        except SystemExit as stop:
            raise RoutingStopped(stop, payload, out, gold.name) from None
    return payload, out, gold.name


def _mark_failed_calls(payload: dict) -> str:
    """``N of M model call(s) failed (first error: ...)`` when a call of the model arm failed and the run
    went on, else ``""``. The result then has status ``partial``, as one the cap stopped has."""
    model = payload.get("model") or {}
    if not model.get("n_failed"):
        # mutation-ok[return-none]: the caller reads the empty string and None alike, as false
        return ""
    payload["status"] = "partial"
    error = next(row["error"] for row in model["per_query"] if row.get("error"))
    return f"{model['n_failed']} of {model['n_calls']} model call(s) failed (first error: {error})"


class RoutingStopped(SystemExit):
    """A routing run the cap or a model error cut short: it exits as before, and carries the saved result for --json."""

    def __init__(self, stop: SystemExit, payload: dict, out: Path, skill: str | None) -> None:
        super().__init__(*stop.args)  # the message, already printed by stop_if_partial
        self.code = stop.code
        self.result = (payload, out, skill)


def cmd_skill_routing(args: argparse.Namespace) -> None:
    """`skill routing`, and with --json its cli_output.v1 document. Report only: the leaf issues no verdict.

    The lexical floor from self-derived (heading) queries is triage, not a routing rate, so
    ``summary.queries_self_derived`` is carried next to every score.
    """
    if not getattr(args, "json", False):
        cmd_routing(args)
        return
    from dokimi import cli_output

    stopped = None
    with cli_output.quiet_stdout():
        try:
            done = cmd_routing(args)
        except RoutingStopped as stop:  # the result is saved: its document is printed, then the exit stands
            done, stopped = stop.result, stop
    if done is None:  # --dry-run: an estimate, nothing measured
        cli_output.emit_estimate("skill routing", {"dry_run": True, "estimate": args.estimate_doc},
                                 cap_usd=args.max_usd)
        return
    _emit_saved("skill routing", args, done, stopped, subjects=[{"subject": done[2], "verdict": None}])
    if stopped is not None:
        raise stopped


def _emit_saved(kind: str, args: argparse.Namespace, done: tuple, stopped: SystemExit | None,
                subjects: list | None) -> None:
    """The document of a routing result that was saved: complete, budget_stopped (exit 3), partial (a failed call)."""
    from dokimi import cli_output
    from dokimi.novelty.client import total_spend

    payload, out, _skill = done
    lexical, model = payload.get("lexical") or {}, payload.get("model") or {}
    cost = cli_output.cost_from_spend(total_spend(getattr(args, "cost_clients", None) or []),
                                      cap_usd=args.max_usd)
    summary = {"n_candidates": payload["n_candidates"]}
    if "lexical" in payload:  # a skill routing measurement: the lexical floor and the model's rate
        summary.update(queries_self_derived=payload["queries_self_derived"],
                       lexical_recall_at_1=lexical.get("recall_at_1"),
                       model_selection_rate=model.get("selection_rate"))
    fields: dict[str, Any] = {"subjects": subjects, "summary": summary, "artifacts": {"out": str(out)}, "cost": cost}
    if stopped is None:
        cli_output.emit_leaf(kind, payload, **fields)
    else:  # the exit the run took decides the status: 3 budget_stopped, 1 partial (a failed call)
        message = (payload.get("partial") or {}).get("message") if stopped.code == EXIT_INCONCLUSIVE else None
        cli_output.emit(cli_output.stop_document(kind, payload, stopped, limit_code=cli_output.limit_code_of(payload),
                                                  reason=message, **fields))


def _refuse_no_queries(args: argparse.Namespace, queries: list[str], self_derived: bool,
                       out: Path, n_candidates: int,
                       queries_source: str | None = None) -> NoReturn:
    """Save the ``no_queries`` record (``routing.v1``), then exit saying why no query was scored. A routing
    result already at ``out`` (a finished, partial or failed measurement) is kept and the record is not
    written (#687)."""
    from dokimi.artifacts import save_artifact

    # Written too, so a batch run leaves a record of why it has no rate.
    reason = no_queries_reason(args, queries, self_derived)
    hint = (f"no usable queries: {reason}. Pass --queries <file> with requests written independently "
            f"of the artifact, one per line or a JSON list.")
    if _holds_result(out):
        raise InputError(f"{hint} Kept the earlier routing result in {out}; no no_queries record was written")
    save_artifact("routing", {"artifact": args.artifact, "status": "no_queries", "reason": reason,
                              "queries_self_derived": self_derived,
                              "queries_source": queries_source or ("none" if self_derived else None),
                              "n_candidates": n_candidates}, out)
    raise InputError(f"{hint} Wrote {out} with status no_queries")


def _holds_result(out: Path) -> bool:
    """Whether ``out`` holds a routing result a ``no_queries`` record must not replace: a JSON object with a
    status other than ``no_queries``, or an all-vs-all one (a finished one has no status). A file that is
    missing, unreadable or not one is replaced, as before."""
    try:
        earlier = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: nesting too deep for json
        return False
    if not isinstance(earlier, dict):
        return False
    return earlier.get("mode") == "all_vs_all" or earlier.get("status", "no_queries") != "no_queries"
