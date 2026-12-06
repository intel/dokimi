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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from dokimi.cli_model_ref import add_model_flag
from dokimi import cli_flags
from dokimi.llm import PROVIDERS as API_PROVIDERS
from dokimi.cli_types import positive_usd
from dokimi.defaults import DEFAULT_ANSWER_PROVIDER
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_USAGE
from dokimi.files import InputError, read_json_input

PROVIDERS = list(API_PROVIDERS)  # tool calling: no CLI backend
#: Where the artifact goes without --out or --out-dir.
DEFAULT_OUT = "tool_preference.json"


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


@dataclass
class _PreferenceResult:
    """The measured data, published artifact paths and command exit."""

    data: dict
    payload: dict | None = None
    artifacts: dict[str, str] = field(default_factory=dict)
    exit_code: int = 0
    reason: str | None = None
    write_error: Exception | None = None

    def save(self, path: str, *, key: str = "out") -> None:
        from dokimi.artifacts import ArtifactValidationError, save_artifact

        try:
            written = save_artifact("tool_preference", self.data, path)
        except (OSError, ValueError) as exc:
            self.write_error = exc
            if isinstance(exc, ArtifactValidationError):
                self.exit_code, self.reason = EXIT_FAILURE, f"tool_preference artifact rejected: {exc}"
            else:
                self.exit_code, self.reason = EXIT_USAGE, f"cannot write {path}: {exc}"
            raise  # the run directory records the write error as its failure reason
        if key == "out":
            self.payload = written
        self.artifacts[key] = path


def _write_items(path: str, items: list) -> None:
    """Write the probe items to ``path``, or exit 2 naming it when it cannot be written."""
    from dokimi.process_io import checked_json_text

    try:
        Path(path).write_text(checked_json_text(json.dumps(items, indent=1)), encoding="utf-8", errors="replace")
    except (OSError, ValueError) as exc:  # a ValueError is two equal keys once read back (#1163)
        raise InputError(f"cannot write --items-out {path}: {exc}") from exc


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
        raise InputError(f"cannot write {path}: {exc}") from exc


def _preference(args: argparse.Namespace) -> _PreferenceResult:
    doc, factors, items, pairs = _expand(args)
    _refuse_files_in_a_run(args)
    if args.items_out:
        _write_items(args.items_out, items)
        print(f"items -> {args.items_out}")
    if args.dry_run:
        return _PreferenceResult({"dry_run": True, "groups": len(doc["groups"]), "items": len(items),
                                  "pairs": pairs, "controls": len(items) - pairs, "reps": args.reps,
                                  "calls": len(items) * args.reps, "factors": factors})
    if not args.model:
        raise InputError("--model is required unless --dry-run")
    out = args.out_json if args.out_json is not None or args.out_dir is not None else DEFAULT_OUT
    if out is not None:
        _check_out_json_writable(out)
    if args.out_dir is None:
        result = _PreferenceResult(_probe(args, doc, items, factors))
    else:
        result = _probe_in_run(args, doc, items, factors)
    if result.write_error is None and out is not None:
        try:
            result.save(out, key="copy" if args.out_dir is not None else "out")
        except (OSError, ValueError):
            pass  # result.save retained the cause and charged usage
    if result.write_error is not None:
        print(f"Error: {result.reason}", file=sys.stderr)
    else:
        result.exit_code, result.reason = _report(args, result.data, result.artifacts["out"],
                                                 also=result.artifacts.get("copy"))
    return result


def _expand(args: argparse.Namespace) -> tuple[dict, list, list, int]:
    """Return the groups document, factors, items and number of pair items, with the counts printed."""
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
    return doc, factors, items, n_pair


def _probe(args: argparse.Namespace, doc: dict, items: list, factors: list,
           on_result: Callable[[dict], None] | None = None,
           on_stop: Callable[[dict], None] | None = None) -> dict:
    """Run every item ``--reps`` times and return the tool_preference.v1 document, unsaved; on a stop,
    ``on_stop`` gets the document of the calls that ended before it (``tool_preference.run_probe``)."""
    from dokimi import tool_preference as tp

    def progress(done: int, total: int) -> None:
        if done % 100 == 0 or done == total:
            print(f"  {done}/{total}", file=sys.stderr, flush=True)

    def payload(results: list) -> dict:
        return tp.payload(doc, items, results, model=args.model, provider=args.provider,
                          reps=args.reps, factors=factors, max_tokens=args.max_tokens,
                          max_cost_usd=args.max_usd)

    results = tp.run_probe(items, _first_turn_caller(args.model, args.provider, args.max_tokens),
                           reps=args.reps, concurrency=args.concurrency, on_progress=progress,
                           max_cost_usd=args.max_usd, on_result=on_result,
                           on_stop=(lambda kept: on_stop(payload(kept))) if on_stop else None)
    return payload(results)


def _probe_in_run(args: argparse.Namespace, doc: dict, items: list, factors: list) -> _PreferenceResult:
    """The probe in its run directory, ``--out-dir`` (docs/run-directories.md): its plan, a result.v1 status
    per call as it ends, the tool_preference.v1 artifact; a --max-usd stop ends the run ``incomplete`` with
    its reason. Returns the measured data and the saved artifact or write error."""
    from dokimi import tool_preference as tp
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root
    from dokimi.spend import SpendCapReached

    by_id = {i["id"]: i for i in items}
    result = None
    try:
        with open_run(runs_root().path, out_dir=args.out_dir) as run:
            run.write_plan(tp.plan(items, model=args.model, reps=args.reps, max_cost_usd=args.max_usd))
            where = str(run.artifact_path("tool_preference"))
            data = _probe(args, doc, items, factors,
                          on_result=lambda r: tp.record_result(run, by_id[r["item_id"]], r, args.model),
                          on_stop=lambda partial: _keep_stopped(partial, where))
            result = _PreferenceResult(data)
            result.save(where)
            stop = _budget_stop(args, data)
            if stop is not None:  # rundir records this stop's reason in run.json; _report exits 3
                raise SpendCapReached(stop[1], reason=stop[0])
    except SpendCapReached:
        if result is None:
            raise
    except (OSError, ValueError) as exc:
        if result is None or result.write_error is not exc:
            raise
    return result


def _keep_stopped(data: dict, path: str) -> None:
    """Save the tool_preference.v1 of a run a stop ended, the calls not run ``skipped``; a failed save is
    reported, and the stop goes on (docs/run-directories.md)."""
    from dokimi.artifacts import save_artifact

    try:
        save_artifact("tool_preference", data, path)
    except (OSError, ValueError) as exc:  # a rejected payload (ArtifactValidationError) included
        print(f"Warning: the run was stopped; cannot save {path}: {exc}", file=sys.stderr)
        return
    print(f"The run was stopped: {data['summary']['n_skipped']} of {len(data['results'])} call(s) not run; "
          f"the calls that ended -> {path}", file=sys.stderr)


def _budget_stop(args: argparse.Namespace, data: dict) -> tuple[str, str] | None:
    """Why calls were skipped (``spend_cap`` or ``no_price``, and the message), or None when none was."""
    u = data["usage"]
    if not data["summary"]["n_skipped"]:
        return None
    if u["cost_known_calls"] == u["n_calls"]:
        return "spend_cap", f"--max-usd {args.max_usd:g} reached"
    return "no_price", "a call came back with no price, so --max-usd cannot be enforced"


def _report(args: argparse.Namespace, data: dict, where: str, *, also: str | None) -> tuple[int, str | None]:
    """Print the summary and cost and return the exit code and reason."""
    _print_summary(data["summary"])
    u = data["usage"]
    results = data["results"]
    print(f"cost: {u['cost_usd']} USD over {u['n_calls']} calls ({u['cost_known_calls']} priced)")
    print(f"-> {where}" + (f" (copy: {also})" if also else ""))
    if args.max_usd and u["cost_known_calls"] < u["n_calls"] and data["summary"]["n_skipped"] == 0:
        print(f"Warning: {u['n_calls'] - u['cost_known_calls']} call(s) had no price and did not count "
              f"toward --max-usd", file=sys.stderr)
    if data["summary"]["n_calls"] and data["summary"]["n_errors"] == data["summary"]["n_calls"]:
        first = next(r["error"] for r in results if r["error"])
        message = f"all {len(results)} call(s) failed ({first}); see results[].error in {where}"
        print(f"Error: {message}", file=sys.stderr)
        return EXIT_FAILURE, message
    stop = _budget_stop(args, data)
    if stop is not None:
        print(f"Error: {stop[1]}; {data['summary']['n_skipped']} of {len(results)} call(s) not run, "
              f"the summary covers the rest. See {where}", file=sys.stderr)
        return EXIT_INCONCLUSIVE, stop[1]
    return 0, None


def _emit_preference(args: argparse.Namespace, result: _PreferenceResult) -> None:
    """Print the dry-run counts or the outcome, with every artifact that was written."""
    from dokimi import cli_output

    kind = "tools preference"
    if args.dry_run:
        cli_output.emit_estimate(kind, result.data, cap_usd=args.max_usd, written=args.items_out)
        return
    usage = result.data["usage"]
    cost = cli_output.cost_of(spent_usd=usage["cost_usd"], calls=usage["n_calls"], cap_usd=args.max_usd,
                              priced=usage["cost_known_calls"] == usage["n_calls"] if usage["n_calls"] else None)
    status = {0: "complete", EXIT_INCONCLUSIVE: "budget_stopped"}.get(result.exit_code, "failed")
    limits = [{"code": "max_usd", "text": result.reason}] if result.exit_code == EXIT_INCONCLUSIVE else []
    error = None
    if result.exit_code == EXIT_USAGE and result.reason is not None:
        error = cli_output.error_object("input", result.reason)
    # A refused path after the calls exits 2 from here, so its document names the help step itself (#94 F2).
    help_argv = getattr(args, "_leaf_help_argv", None)
    next_steps = ([cli_output.free_step(help_argv, "Show the accepted syntax of this command.")]
                  if error is not None and help_argv else None)
    cli_output.emit_leaf(kind, result.payload, status=status, reason=result.reason, error=error,
                         cost=cost, limits=limits, artifacts=result.artifacts or None, next_steps=next_steps)


def cmd_tools_preference(args: argparse.Namespace) -> None:
    if not args.json:
        result = _preference(args)
    else:
        from dokimi import cli_output

        with cli_output.quiet_stdout():
            result = _preference(args)
        _emit_preference(args, result)
    if result.exit_code:
        raise SystemExit(result.exit_code)


def _refuse_files_in_a_run(args: argparse.Namespace) -> None:
    """With --out-dir, before anything is written: the directory must be new or empty, and --out and --items-out
    are files outside every run directory: in this run's or in one holding a ``run.json`` they could replace
    its run.json, plan or result, and a parent of the run directory becomes a directory (docs/run-directories.md)."""
    from dokimi.runs.rundir import in_a_run, refuse_taken

    if args.out_dir is None:
        return
    if not args.dry_run:
        refuse_taken(Path(args.out_dir))
    for flag, path in (("--out", args.out_json), ("--items-out", args.items_out)):
        if path is None:
            continue
        try:
            inside = in_a_run(Path(path), Path(args.out_dir))
            holds = Path(args.out_dir).resolve().is_relative_to(Path(path).resolve())
        # A symlink loop raises RuntimeError before Python 3.13.
        except (OSError, RuntimeError) as exc:
            raise InputError(f"cannot resolve {flag} {path}: {exc}") from exc
        if inside:
            raise InputError(f"{flag} {path} is in a run directory, where it could replace the run's own files: "
                             "give a file outside every run directory (docs/run-directories.md)")
        if holds:
            raise InputError(f"{flag} {path} holds the run directory {args.out_dir}, which the run makes a directory: "
                             "give a file outside every run directory (docs/run-directories.md)")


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
    cli_flags.add(pref_p, "output", "--out", default=None, dest="out_json",
                  help=f"tool_preference.v1 JSON path (default: {DEFAULT_OUT}; with --out-dir, a copy only when given)")
    cli_flags.add(pref_p, "output", "--out-dir", default=None, dest="out_dir", metavar="DIR",
                  help="Run in this new run directory: run.json, plan.v1, result.v1 and tool_preference.v1.json "
                       "(docs/run-directories.md)")
    pref_p.add_argument("--items-out", default=None, dest="items_out",
                        help="Also write the expanded items (messages + tools per item) here")
    pref_p.add_argument("--dry-run", action="store_true", dest="dry_run",
                        help="Build and count the items; call nothing")
    pref_p.add_argument("--json", action="store_true",
                        help="Print cli_output.v1 on stdout (the tool_preference.v1 payload under data; the item "
                             "counts under a dry run)")
    pref_p.set_defaults(func=cmd_tools_preference, emits_cli_output=True, cli_kind="tools preference", input_help_next=True)
