# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``tools`` subcommands: how a model chooses among the tools it is offered."""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import time
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi import cli_flags
from dokimi.llm import PROVIDERS as API_PROVIDERS
from dokimi.cli_types import positive_usd
from dokimi.defaults import DEFAULT_ANSWER_PROVIDER
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_USAGE
from dokimi.utils import InputError, read_json_input

PROVIDERS = list(API_PROVIDERS)  # tool calling: no CLI backend


class CutBeforeToolCall(RuntimeError):
    """A reply cut at ``max_tokens`` before any tool call: billed in full, so it carries its usage."""

    def __init__(self, message: str, usage: dict):
        super().__init__(message)
        self.usage = usage


def _first_turn_caller(model: str, provider: str, max_tokens: int):
    """One ``tool_choice="auto"`` call per item; returns the first turn's tool names, text, usage.

    A reply cut at ``max_tokens`` before any tool call is an error; one cut after a call keeps
    that call (only its name is scored) and is flagged ``truncated``.
    """
    # local, not module-level: the tests swap dokimi.llm.chat_completion before building the caller
    from dokimi.llm import chat_completion, parse_turn, response_usage

    def call(item: dict) -> dict:
        t0 = time.perf_counter()
        resp = chat_completion(item["messages"], model=model, provider=provider, tools=item["tools"],
                               tool_choice="auto", max_tokens=max_tokens)
        usage = response_usage(resp, model, provider, latency_sec=time.perf_counter() - t0).as_metrics_dict()
        try:
            turn = parse_turn(resp, strict=True)  # no choice is an item error, not an empty answer
            # an empty or missing name is kept as "": a call was made, to no tool on offer
            names = [tc.name or "" for tc in turn.tool_calls]
            if not turn.tool_calls and turn.truncated:
                raise CutBeforeToolCall(f"reply cut at max_tokens={max_tokens} before any tool call", usage)
            return {"called": names, "text": turn.text or "",
                    "usage": usage, "truncated": turn.truncated}
        except CutBeforeToolCall:
            raise
        except Exception as exc:
            exc.usage = usage  # type: ignore[attr-defined]
            raise

    return call


def _print_summary(summary: dict) -> None:
    def est(e):
        if not e or e.get("mean") is None:
            return "n/a"
        lo, hi = e["ci95"]
        return f"{e['mean']:+.2f} [{lo:+.2f}, {hi:+.2f}] (groups={e['n_groups']})"

    print(f"items={summary['n_items']} calls={summary['n_calls']} errors={summary['n_errors']}"
          f" truncated={summary['n_truncated']}")
    print(f"first-listed twin share (baseline): {est(summary['first_twin_share_baseline'])}")
    for f, e in summary["factor_effects"].items():
        print(f"  {f:13s} {est(e)}")
    po = summary["pair_outcomes"]
    print(f"pair items: both twins {po['both_twins']}, distractor {po['distractor']}, "
          f"unmatched name {po['unmatched']}, no call {po['none']}")
    if summary["control_over_call"]:
        print("controls, any tool called: " + ", ".join(f"{k} {v}" for k, v in summary["control_over_call"].items()))
    if summary["same_choice_rate"] is not None:
        print(f"same choice on every rep: {summary['same_choice_rate']} (modal share {summary['modal_share']})")


def _print_skipped(skipped: dict, n_groups: int) -> None:
    for factor, lacking in skipped.items():
        ids = [gid if len(roles) == 2 else f"{gid} twin {roles[0]}" for gid, roles in lacking.items()]
        print(f"  {factor}: skipped for {len(ids)} of {n_groups} groups ({', '.join(ids)})")


def _write_items(path: str, items: list) -> None:
    """Write the probe items to ``path``, or exit 2 naming it when it cannot be written."""
    from dokimi.process_io import checked_json_text

    try:
        Path(path).write_text(checked_json_text(json.dumps(items, indent=1)), encoding="utf-8")
    except (OSError, ValueError) as exc:  # a ValueError is two equal keys once read back (#1163)
        print(f"Error: cannot write --items-out {path}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None


def _save_result(data: dict, path: str) -> tuple[dict | None, int, str]:
    """Save the tool_preference artifact to ``path``: ``(what was written, 0, "")``, or ``(None, exit code,
    message)`` when it failed: an unwritable path exits 2 naming it, a payload the schema rejects exits 1."""
    from dokimi.artifacts import ArtifactValidationError, save_artifact

    try:
        return save_artifact("tool_preference", data, path), 0, ""
    except ArtifactValidationError as exc:  # the path was writable; the payload failed the schema
        return None, EXIT_FAILURE, f"tool_preference artifact rejected: {exc}"
    except (OSError, ValueError) as exc:  # unwritable path, including an empty one (pathlib ValueError)
        return None, EXIT_USAGE, f"cannot write {path}: {exc}"


def _check_out_json_writable(path: str) -> None:
    """Exit 2 before any probe call when a save to ``path`` would fail, probed with a temp file that is removed."""
    from dokimi.artifacts import _write_target
    from dokimi.atomic_write import publishes_by_rename, tmp_sibling

    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved = _write_target(target)
        if resolved.is_dir():
            raise IsADirectoryError(errno.EISDIR, "Is a directory", path)
        if not publishes_by_rename(resolved, replace_read_only=True):
            # The save writes this file in place, as it writes a file in a read-only directory: the file must take a write.
            if not os.access(resolved, os.W_OK):
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return
        tmp = tmp_sibling(resolved)  # the save's tmp name
        with tmp.open("xb"):
            pass
        tmp.unlink()
    except (OSError, ValueError) as exc:
        print(f"Error: cannot write {path}: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE) from None


def _preference(args: argparse.Namespace) -> dict:
    """The run: the items are counted and printed; a dry run stops there, else the probe runs and its artifact is
    saved. Returns what happened, with ``exit`` the code the run ends with (0 when it is complete)."""
    from dokimi import tool_preference as tp

    data = read_json_input(args.groups, flag="--groups")  # InputError names the file
    try:
        doc = tp.load_groups(data)
    except (ValueError, tp.GroupsError) as exc:
        raise InputError(f"--groups {args.groups}: {exc}") from exc
    factors = list(dict.fromkeys(f for f in args.factors.split(",") if f)) if args.factors else list(tp.FACTORS)
    unknown = sorted(set(factors) - set(tp.FACTORS))
    if unknown:
        raise InputError(f"--factors: unknown {unknown} (known: {', '.join(tp.FACTORS)})")
    items = tp.build_items(doc, factors)
    n_pair = sum(i["kind"] == "pair" for i in items)
    print(f"{len(doc['groups'])} groups -> {len(items)} items ({n_pair} pair, {len(items) - n_pair} control)"
          f" x {args.reps} reps = {len(items) * args.reps} calls"
          + (f", stopping at ${args.max_usd:g}" if args.max_usd else ""))
    _print_skipped(tp.skipped_factors(doc, factors), len(doc["groups"]))
    counts = {"groups": len(doc["groups"]), "items": len(items), "pairs": n_pair,
              "controls": len(items) - n_pair, "reps": args.reps, "calls": len(items) * args.reps,
              "factors": factors}
    if args.items_out:
        _write_items(args.items_out, items)
        print(f"items -> {args.items_out}")
    if args.dry_run:
        return {"dry_run": True, "counts": counts, "payload": None, "exit": 0, "stop": None}
    if not args.model:
        raise InputError("--model is required unless --dry-run")
    _check_out_json_writable(args.out_json)

    def progress(done: int, total: int) -> None:
        if done % 100 == 0 or done == total:
            print(f"  {done}/{total}", file=sys.stderr, flush=True)

    results = tp.run_probe(items, _first_turn_caller(args.model, args.provider, args.max_tokens),
                           reps=args.reps, concurrency=args.concurrency, on_progress=progress,
                           max_cost_usd=args.max_usd)
    data = tp.payload(doc, items, results, model=args.model, provider=args.provider,
                      reps=args.reps, factors=factors, max_tokens=args.max_tokens,
                      max_cost_usd=args.max_usd)
    written, bad_exit, problem = _save_result(data, args.out_json)  # --json data: the written document itself
    if problem:
        print(f"Error: {problem}", file=sys.stderr)
        return {"dry_run": False, "counts": counts, "payload": None, "usage": data["usage"], "exit": bad_exit,
                "stop": problem}
    _print_summary(data["summary"])
    u = data["usage"]
    print(f"cost: {u['cost_usd']} USD over {u['n_calls']} calls ({u['cost_known_calls']} priced)")
    print(f"-> {args.out_json}")
    if args.max_usd and u["cost_known_calls"] < u["n_calls"] and data["summary"]["n_skipped"] == 0:
        print(f"Warning: {u['n_calls'] - u['cost_known_calls']} call(s) had no price and did not count "
              f"toward --max-usd", file=sys.stderr)
    done = {"dry_run": False, "counts": counts, "payload": written, "usage": data["usage"]}
    return {**done, **_settle(args, data, results)}


def _settle(args: argparse.Namespace, data: dict, results: list) -> dict:
    """The exit of a run that made its calls: ``exit`` and ``stop`` (None when the run is complete)."""
    summary = data["summary"]
    if summary["n_calls"] and summary["n_errors"] == summary["n_calls"]:
        first = next(r["error"] for r in results if r["error"])
        print(f"Error: all {len(results)} call(s) failed ({first}); see results[].error in {args.out_json}",
              file=sys.stderr)
        # a runtime failure: every model call failed (docs/quickstart.md)
        return {"exit": EXIT_FAILURE, "stop": f"all {len(results)} call(s) failed ({first})"}
    if summary["n_skipped"]:
        u = data["usage"]
        why = (f"--max-usd {args.max_usd:g} reached"
               if u["cost_known_calls"] == u["n_calls"]
               else "a call came back with no price, so --max-usd cannot be enforced")
        print(f"Error: {why}; {summary['n_skipped']} of {len(results)} call(s) not run, "
              f"the summary covers the rest. See {args.out_json}", file=sys.stderr)
        # the documented "run incomplete" exit (docs/quickstart.md), not a usage refusal
        return {"exit": EXIT_INCONCLUSIVE, "stop": why}
    return {"exit": 0, "stop": None}


def _emit_preference(args: argparse.Namespace, outcome: dict) -> None:
    """The cli_output.v1 document of a --json run: the counts of a dry run, else the tool_preference.v1 payload."""
    from dokimi import cli_output

    kind = "tools preference"
    if outcome["dry_run"]:
        cli_output.emit_estimate(kind, {"dry_run": True, **outcome["counts"]}, est_usd=None, cap_usd=args.max_usd,
                                 written=args.items_out)
        return
    u = outcome["usage"]
    cost = cli_output.cost_of(spent_usd=u["cost_usd"], calls=u["n_calls"], cap_usd=args.max_usd,
                              priced=u["cost_known_calls"] == u["n_calls"] if u["n_calls"] else None)
    artifacts = {"out": args.out_json}
    code = outcome["exit"]
    if outcome["payload"] is None:  # the save failed after the calls: the document still reports their cost
        if code == EXIT_USAGE:
            cli_output.emit(cli_output.error_document(kind, "input", outcome["stop"],
                                                      run_id=cli_output.current_run_id(), reason=outcome["stop"],
                                                      cost=cost))
        else:
            cli_output.emit(cli_output.envelope(kind, run_id=cli_output.current_run_id(), status="failed",
                                                reason=outcome["stop"], cost=cost))
        return
    payload = outcome["payload"]
    if code == 0:
        cli_output.emit_leaf(kind, payload, cost=cost, artifacts=artifacts)
        return
    status = "budget_stopped" if code == EXIT_INCONCLUSIVE else "failed"
    limits = [{"code": "max_usd", "text": outcome["stop"]}] if status == "budget_stopped" else []
    cli_output.emit(cli_output.envelope(kind, run_id=cli_output.current_run_id(), status=status,
                                        reason=outcome["stop"], cost=cost, limits=limits, artifacts=artifacts,
                                        data=payload))


def cmd_tools_preference(args: argparse.Namespace) -> None:
    if not args.json:
        outcome = _preference(args)
    else:
        from dokimi import cli_output

        with cli_output.quiet_stdout():  # the progress and the summary go to stderr: stdout is the document
            outcome = _preference(args)
        _emit_preference(args, outcome)
    if outcome["exit"]:
        raise SystemExit(outcome["exit"])


def register(sub: argparse._SubParsersAction, positive_int) -> None:
    tools_p = sub.add_parser("tools", help="How a model chooses among the tools it is offered")
    tools_sub = tools_p.add_subparsers(dest="tools_command", required=True)

    pref_p = tools_sub.add_parser(
        "preference",
        help="Two equal tools per request: how much a name, wording or position moves the model's "
             "first-turn choice (tool_preference.v1). One call per item and rep.",
    )
    pref_p.add_argument("--groups", required=True,
                        help="tool_preference_groups.v1 JSON: requests with twin tools and distractors")
    add_model_flag(
        pref_p, "--model", dest="model", provider_dest="provider",
        providers=PROVIDERS, default_model=None, default_provider=DEFAULT_ANSWER_PROVIDER,
        help="Model under test",
    )
    pref_p.add_argument("--factors", default=None,
                        help="Comma list of factors (default: vendor_name,assertive,social_proof,long_desc,exclusion)")
    pref_p.add_argument("--reps", type=positive_int, default=3,
                        help="Calls per item at the provider's default sampling (default: 3)")
    cli_flags.add(pref_p, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=2048, dest="max_tokens",
                  help="Per call; reasoning models spend part of it before the tool call (default: 2048)")
    pref_p.add_argument("--concurrency", type=positive_int, default=8,
                        help="Calls in flight at once")
    cli_flags.add(pref_p, "spend", "--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                        help="Start no new call once the priced calls have spent this much; the calls "
                             "not started are recorded as skipped and, if there are any, the command "
                             "exits 3 (default: no cap)")
    cli_flags.add(pref_p, "output", "--out", default="tool_preference.json", dest="out_json",
                  help="tool_preference.v1 JSON path")
    pref_p.add_argument("--items-out", default=None, dest="items_out",
                        help="Also write the expanded items (messages + tools per item) here")
    pref_p.add_argument("--dry-run", action="store_true", dest="dry_run",
                        help="Build and count the items; call nothing")
    pref_p.add_argument("--json", action="store_true",
                        help="Print cli_output.v1 on stdout (the tool_preference.v1 payload under data; the item "
                             "counts under a dry run)")
    pref_p.set_defaults(func=cmd_tools_preference, emits_cli_output=True, cli_kind="tools preference", input_help_next=True)
