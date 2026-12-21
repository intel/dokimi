# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""context subcommand group: what an agent's context window held during a run."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from dokimi import markdown_cell
from dokimi.cli_types import non_negative_int, unit_interval
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError, refuse_device

if TYPE_CHECKING:
    from dokimi.context import ContextTrace


TRACE_COMPARE_EXAMPLE = 'dokimi context trace "before.jsonl" "after.jsonl" --summary --json'
_TRACE_CALLS_EXAMPLE = "dokimi context trace A.jsonl --calls --json"
_TRACE_WINDOW_EXAMPLE = "dokimi context trace A.jsonl --window 128000 --json"


def cmd_context_trace(args: argparse.Namespace) -> None:
    """Per-call prompt size, peak, compactions and tool-output weight of one or more traces."""
    if args.summary:
        _print_trace_summary(args)
    else:
        _print_trace_details(args)


def _read_context_trace(name: str) -> ContextTrace | None:
    from dokimi.context import TraceError, read_trace

    try:
        trace = read_trace(Path(name))
    except TraceError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return None
    for problem in trace.errors:
        print(f"warning: {name}: {problem}", file=sys.stderr)
    return trace


def _print_trace_summary(args: argparse.Namespace) -> None:
    """Print the complete batch and use the exit codes documented in docs/context-window.md."""
    from dokimi.artifacts import stamp

    if not args.json:
        raise InputError(f"--summary requires --json. Compare with: {TRACE_COMPARE_EXAMPLE}")
    if args.calls or args.window is not None:
        example = _TRACE_WINDOW_EXAMPLE if args.window is not None else _TRACE_CALLS_EXAMPLE
        raise InputError(f"--summary cannot be combined with --calls or --window. Use: {example}")

    rows = [_trace_summary_row(name) for name in args.traces]
    print(json.dumps(stamp("context_trace_summary", {"traces": rows}), separators=(",", ":")))
    if any(row["status"] != "ok" for row in rows):
        sys.exit(EXIT_FAILURE)


def _trace_summary_row(name: str) -> dict[str, str | int | None]:
    trace = _read_context_trace(name)
    if trace is None:
        return {
            "path": name, "status": "invalid", "main_calls": None, "peak_prompt_tokens": None,
            "total_prompt_tokens": None, "subagent_calls": None, "compactions": None,
        }
    counts = trace.prompt_summary()
    unknown_prompt = bool(counts["main_calls"]) and counts["total_prompt_tokens"] is None
    if unknown_prompt:
        print(f"warning: {name}: one or more main-thread calls have unknown prompt size", file=sys.stderr)
    if trace.errors or unknown_prompt:
        status = "partial"
    else:
        status = "ok" if counts["main_calls"] else "no_usage"
    return {"path": name, "status": status, **counts}


def _print_trace_details(args: argparse.Namespace) -> None:
    from dokimi import cli_output

    rows, failed, skipped = [], False, False
    for name in args.traces:
        trace = _read_context_trace(name)
        if trace is None:
            failed = True
            continue
        skipped |= bool(trace.errors)
        row = {"trace": name, **trace.summary(args.window)}
        if args.calls:
            row["per_call"] = trace.calls
            row["compaction_events"] = trace.compactions
        rows.append(row)

    if args.legacy_trace:
        if args.json:
            print(json.dumps(rows, indent=2))
        elif rows:
            _print_text(rows, args)
    elif not rows:  # nothing read is a bad input (exit 2) for trace inspect
        raise InputError("no trace could be read (see stderr)")
    elif args.json:
        status = "partial" if failed or skipped else "complete"
        reason = ("one or more traces could not be read (see stderr)" if failed
                  else "lines of a trace were skipped (see stderr)" if skipped else None)
        cli_output.emit_leaf("trace inspect", rows, status=status, reason=reason)
    else:
        _print_text(rows, args)
    if failed or (args.legacy_trace and skipped):
        sys.exit(EXIT_FAILURE)


def _print_text(rows: list[dict], args: argparse.Namespace) -> None:
    print(_table(rows, args.window))
    for row in rows:
        heavy = ", ".join(f"{t['tool']} {t['chars']:,}" for t in row["largest_tool_results"][:3])
        if heavy:
            print(f"{row['trace']}: largest tool results (chars): {heavy}")
        if args.calls:
            series = " ".join("–" if c["prompt_tokens"] is None else str(c["prompt_tokens"])
                              for c in row["per_call"] if c["agent"] is None)
            print(f"{row['trace']}: prompt tokens per call: {series}")


def _table(rows: list[dict], window: int | None) -> str:
    cols = [("calls", "calls"), ("first_prompt_tokens", "first"), ("peak_prompt_tokens", "peak"),
            ("growth_tokens", "growth"), ("compactions", "compact"), ("tool_calls", "tools"),
            ("failed_tool_calls", "failed"), ("repeated_tool_calls", "repeat"),
            ("tool_result_chars", "result chars")]
    if window:
        cols.insert(3, ("peak_fill", "fill"))
    head = "| trace | " + " | ".join(label for _, label in cols) + " |"
    lines = [head, "|" + "---|" * (len(cols) + 1)]
    for row in rows:
        cells = []
        for key, _ in cols:
            value = row[key]
            if value is None:
                cells.append("–")
            elif key == "peak_fill":
                # from the token counts: `value` is already rounded to 4 places, and rounding it
                # again would show 198,999 of 200,000 as 100%
                cells.append(f"{row['peak_prompt_tokens'] / window:.0%}")
            else:
                cells.append(f"{value:,}")
        trace = markdown_cell.cell(row["trace"])
        lines.append(f"| {trace} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _trace_arms(args: argparse.Namespace) -> dict[str, list[str]]:
    """``label -> trace paths`` from ``--arm LABEL=GLOB`` and the positional traces."""
    arms: dict[str, list[str]] = {}
    for spec in args.arm or []:
        label, sep, pattern = spec.partition("=")
        if not sep or not label:
            _refuse(f"--arm wants LABEL=GLOB, got {spec!r}")
        arms.setdefault(label, []).extend(_expand_pattern(pattern, "--arm") or [pattern])
    if args.traces:
        arms.setdefault("runs", []).extend(args.traces)
    if not arms:
        _refuse("give traces, or --arm LABEL=GLOB")
    return arms


def _expand_pattern(pattern: str, what: str) -> list[str]:
    """The sorted matches of a glob ``pattern``; a directory it has to list but cannot is a bad input (exit 2), not a smaller set."""
    from dokimi.pattern_glob import expand

    try:
        return expand(pattern)
    except OSError as exc:
        _refuse(f"{what} {pattern!r}: cannot list the directory {exc.filename}: {exc.strerror or exc}")


def _refuse(message: str) -> NoReturn:
    """Stop on a bad invocation: ``cli.main`` prints ``Error: <message>`` and exits 2 (the ``input`` document under --json)."""
    raise InputError(message)


def _read_arms(arms: dict[str, list[str]], shell: str) -> tuple[dict[str, list], bool]:
    """The runs of each arm, and whether some trace could not be read (reported on stderr).

    Nothing read at all is a bad input (exit 2), not a partial result."""
    from dokimi.context import TraceError
    from dokimi.context.consistency import read_run

    loaded: dict[str, list] = {}
    failed = False
    for label, names in arms.items():
        loaded[label] = []
        for name in _unique_traces(label, names):
            try:
                loaded[label].append(read_run(Path(name), shell))
            except TraceError as exc:
                print(f"✗ {exc}", file=sys.stderr)
                failed = True
    if not any(loaded.values()):
        raise InputError("no trace could be read (see stderr)")
    return loaded, failed


def _consistency_inputs(args: argparse.Namespace) -> tuple[dict | None, dict | None]:
    from dokimi.context.consistency import load_contract, load_outcomes

    try:
        contract = load_contract(Path(args.contract)) if args.contract else None
        outcomes = load_outcomes(Path(args.outcomes)) if args.outcomes else None
    except (OSError, ValueError) as exc:
        _refuse(str(exc))
    if args.shell == "call" and contract and any(action.change for action in contract["actions"].values()):
        _refuse("a contract with a change filter requires --shell split")
    return contract, outcomes


def cmd_context_consistency(args: argparse.Namespace) -> None:
    """Result stability, path stability and contract conformance of repeated runs of one task."""
    from dokimi.context.consistency import apply_outcomes, profile

    arms = _trace_arms(args)
    contract, outcomes = _consistency_inputs(args)
    loaded, failed = _read_arms(arms, args.shell)
    missing: set[str] = set()
    if outcomes is not None:  # over every arm at once: a key that two arms share is caught
        try:
            missing = set(apply_outcomes([r for runs in loaded.values() for r in runs], outcomes))
        except ValueError as exc:
            _refuse(str(exc))

    report = {}
    for label, runs in loaded.items():
        for run in runs:
            if run.name in missing:
                print(f"warning: {label}: no outcome for {run.name}; left unjudged", file=sys.stderr)
        if len(runs) < 2:
            print(f"warning: {label}: {len(runs)} run(s); path stability needs at least 2", file=sys.stderr)
        report[label] = profile(runs, contract, args.threshold)
        report[label]["outcome_source"] = "outcomes file" if outcomes is not None else "harness result event"
        report[label]["shell"] = args.shell  # the grain the step counts were taken at

    _emit_consistency(report, as_json=args.json, failed=failed)


def _emit_consistency(report: dict, *, as_json: bool, failed: bool) -> None:
    from dokimi import cli_output

    inconclusive = any(p.get("contract", {}).get("inconclusive_runs") for p in report.values())
    reason = None
    if failed:
        reason = "one or more traces could not be read (see stderr)"
    elif inconclusive:
        reason = "a contract could not be checked because writes could not be labelled"
    if as_json:
        cli_output.emit_leaf("trace consistency", report, status="partial" if reason else "complete", reason=reason)
    else:
        print(_consistency_text(report))
    if failed:
        sys.exit(EXIT_FAILURE)
    if inconclusive:
        sys.exit(EXIT_INCONCLUSIVE)


def cmd_context_prefilter(args: argparse.Namespace) -> None:
    """Which guidance claims the sessions triggered, acted on, or were corrected on: candidates for ablation."""
    from dokimi import cli_output
    from dokimi.context.prefilter import build_report, render_table

    guidance = Path(args.guidance)
    refuse_device(guidance, "guidance")
    try:
        text = guidance.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # missing, a directory, unreadable: an input refusal, exit 2
        _refuse(f"guidance {guidance}: {exc.strerror or exc}")

    unreadable: list = []
    sessions, failed = _read_sessions(args.sessions, unreadable)
    if not sessions:
        _refuse("no session could be read")
    report = build_report(guidance.name, text, sessions, window=args.window, min_sessions=args.min_sessions,
                          rare_max=args.rare_max, in_use_rate=args.in_use_rate)
    if not report["claims"]:
        print(f"warning: no rules found in {guidance}", file=sys.stderr)
    if args.json:
        skipped = any(s.errors for s in [*sessions, *unreadable])  # #938: a dropped session's records count
        reason = ("one or more sessions could not be read (see stderr)" if failed
                  else "records of a session were skipped (see stderr)" if skipped else None)
        cli_output.emit_leaf("trace prefilter", report, status="partial" if reason else "complete", reason=reason)
    else:
        print(render_table(report))
    if failed:
        sys.exit(EXIT_FAILURE)


def _read_sessions(names: list[str], dropped: list | None = None) -> tuple[list, bool]:
    """Every readable session of ``names``: JSONL logs or Goose stores; a quoted glob expands.

    A file is read once however often it is named (a repeat, a glob that overlaps, a symlink to it). A Claude Code
    session is read with its subagents' transcripts; such a transcript named on its own is skipped with a warning.
    Logs that share a record (a resumed or forked session) are one session. Given ``dropped``, the sessions left out
    (Goose sessions of unreadable messages only, subagent transcripts named alone) are appended there, so their
    errors can still set the status.
    """
    from dokimi.context.goose_log import is_goose_store, read_goose_store
    from dokimi.context.session_log import SessionError, merge_repeats, read_session_tree, subagent_files

    paths = _session_paths(names)
    folded: set[str] = set()
    for path in paths:
        try:
            folded.update(os.path.realpath(sub) for sub in subagent_files(Path(path)))
        except SessionError:  # read_session_tree below reports the directory
            pass
    loaded, failed = [], False
    for path in paths:
        if os.path.realpath(path) in folded:  # read with its session
            continue
        unreadable: list = []  # sessions left out (see above): not counted, still reported
        try:
            source = Path(path)
            refuse_device(source)  # before is_goose_store's header read, which blocks on an idle terminal
            sessions = (read_goose_store(source, unreadable) if is_goose_store(source)
                        else [read_session_tree(source)])
        except (SessionError, InputError) as exc:  # report it, and still read the sessions that do
            print(f"✗ {exc}", file=sys.stderr)
            failed = True
            sessions = []
        _warn_skipped_records([*sessions, *unreadable])
        for session in sessions:
            if session.sidechain_only:
                print(f"warning: {path}: a subagent transcript without its session log; skipped", file=sys.stderr)
                unreadable.append(session)
            else:
                loaded.append(session)
        if dropped is not None:
            dropped.extend(unreadable)
    loaded, notes = merge_repeats(loaded)
    for note in notes:
        print(f"warning: {note}", file=sys.stderr)
    return loaded, failed


def _warn_skipped_records(sessions: list) -> None:
    """One stderr line per skipped record of ``sessions``, and a count of those past the listing limit."""
    for session in sessions:
        for problem in session.errors:
            print(f"warning: {session.name}: {problem}", file=sys.stderr)
        if session.errors_dropped:
            noun = "record" if session.errors_dropped == 1 else "records"
            print(f"warning: {session.name}: {session.errors_dropped} more skipped {noun} not listed", file=sys.stderr)


def _session_paths(names: list[str]) -> list[str]:
    """The files ``names`` stand for, each once: ``~`` expanded, a literal file kept, a glob expanded."""
    paths, seen = [], set()
    for name in names:
        expanded = os.path.expanduser(name)  # a literal file is checked after ~ is expanded, before any glob
        matches = [expanded] if os.path.exists(expanded) else _expand_pattern(expanded, "session path")
        for path in matches or [expanded]:
            real = os.path.realpath(path)
            if real in seen:
                print(f"warning: {path} given twice; counted once", file=sys.stderr)
                continue
            seen.add(real)
            paths.append(path)
    return paths


def _unique_traces(label: str, names: list[str]) -> list[str]:
    """Each trace once: a repeated ``--arm`` or overlapping globs must not count one run twice."""
    seen: dict[str, str] = {}
    for name in names:
        if os.path.abspath(name) in seen:
            print(f"warning: {label}: {name} given twice; counted once", file=sys.stderr)
        seen.setdefault(os.path.abspath(name), name)
    return list(seen.values())


def _fmt(v, pct=False) -> str:
    if v is None:
        return "–"
    return f"{v:.0%}" if pct else f"{v:.2f}"


def _consistency_text(report: dict) -> str:
    cols = ["runs", "judged", "success", "pass^k", "mix JSD", "order dist", "action dist", "calls CV",
            "strategies", "conform"]
    lines = ["| arm | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 1)]
    for label, p in report.items():
        r, path = p["result"], p["path"]
        hats = [k for k in r if k.startswith("pass^")]
        top = hats[-1] if hats else None
        conform = p.get("contract", {}).get("conformance_rate")
        lines.append("| " + " | ".join([
            label, str(r["runs"]), str(r["judged"]), _fmt(r["success_rate"], True),
            f"{_fmt(r[top], True)} ({top})" if top else "–",
            _fmt(path["mix_jsd"]), _fmt(path["order_distance"]), _fmt(path["action_distance"]),
            _fmt(path["tool_calls_cv"]), str(len(p["strategies"])), _fmt(conform, True)]) + " |")
    for label, p in report.items():
        lines.append(f"\n{label}: {p['verdict']}  (outcome from {p['outcome_source']})")
        for i, g in enumerate(p["strategies"], 1):
            shown = " → ".join(g["path"][:12]) + (" …" if len(g["path"]) > 12 else "")
            lines.append(f"  S{i} ×{len(g['runs'])} {g['verdict']} ({g['passed']}/{g['judged']}): {shown}")
        if c := p.get("contract"):
            lines.extend(_contract_text(c, p["result"]["runs"]))
    return "\n".join(lines)


def _contract_text(contract: dict, runs: int) -> list[str]:
    lines = [f"  ✗ {rule}: {count}/{runs} runs" for rule, count in contract["violations"].items()]
    if count := contract["passed_but_nonconforming"]:
        lines.append(f"  ! {count} passing run(s) broke the contract")
    if count := contract["inconclusive_runs"]:
        lines.append(f"  ? {count}/{runs} runs: contract inconclusive")
    for run, actions in contract["unlabelled_writes"].items():
        details = ", ".join(f"{action}: {count} unlabelled write(s)" for action, count in actions.items())
        lines.append(f"  ? {run}: {details}")
    return lines


def _register_trace(sub, positive_int, *, legacy: bool = False) -> None:
    options = {}
    if legacy:
        options = {
            "formatter_class": argparse.RawDescriptionHelpFormatter,
            "description": (
                f"Compare peak and total: {TRACE_COMPARE_EXAMPLE}\n"
                "  Read traces[].peak_prompt_tokens, total_prompt_tokens, main_calls and status.\n"
                f"Window fill:           {_TRACE_WINDOW_EXAMPLE}\n"
                "  Read peak_prompt_tokens and peak_fill (a fraction); use your window size.\n"
                f"Calls and compaction:  {_TRACE_CALLS_EXAMPLE}\n"
                "  Read per_call and compaction_events. Main-thread calls have agent: null.\n\n"
                "Reads Claude Code stream-json locally. Prompt tokens include fresh input,\n"
                "cache writes and cache reads across compactions. Subagents count separately.\n"
                "new_tokens measures fresh input and cache writes.\n\n"
                "Summary writes a row per argument, in order, including repeats and missing paths.\n"
                "Exit 0: all rows ok. Exit 1: full JSON on stdout; inspect status and stderr.\n"
                "A measured zero is 0. An unavailable prompt size is null.\n"
                "--summary requires --json and conflicts with --calls and --window."
            ),
        }
    inspect_p = sub.add_parser(
        "trace" if legacy else "inspect",
        help="Prompt size at every model call of a Claude Code stream-json trace: what start-up "
        "loaded, how the history grew, compactions, which tool results weighed most, failed and "
        "repeated tool calls. Several traces print as one comparison table.",
        **options,
    )
    inspect_p.add_argument("traces", nargs="+",
                           help="`claude -p --output-format stream-json --verbose` output files")
    inspect_p.add_argument("--window", type=positive_int, default=None,
                           help="Context window of the model in tokens; adds the peak's fill fraction")
    inspect_p.add_argument("--calls", action="store_true",
                           help="Also give every call's token counts and every compaction event")
    inspect_p.add_argument("--json", action="store_true",
                           help=("Print JSON on stdout" if legacy else
                                 "Print cli_output.v1 on stdout (the summaries under data)"))
    inspect_p.set_defaults(func=cmd_context_trace, summary=False, legacy_trace=legacy)
    if legacy:
        inspect_p.add_argument("--summary", action="store_true", help="Print compact context_trace_summary.v1 JSON")
    else:
        inspect_p.set_defaults(emits_cli_output=True, cli_kind="trace inspect")


def register(sub, positive_int) -> None:
    """Add local analysis of Claude Code traces and sessions."""
    context_p = sub.add_parser(
        "context",
        help="Compare Claude Code trace tokens. See context trace --help.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=f"Compare Claude Code traces (local, no model call):\n  {TRACE_COMPARE_EXAMPLE}",
    )
    _register_trace(context_p.add_subparsers(dest="context_cmd", required=True), positive_int, legacy=True)

    trace_p = sub.add_parser(
        "trace",
        help="What an agent's context window held during a run, read from its trace. No LLM call.",
    )
    trace_sub = trace_p.add_subparsers(dest="trace_cmd", required=True)
    _register_trace(trace_sub, positive_int)

    cons_p = trace_sub.add_parser(
        "consistency",
        help="Repeated runs of one task, read from their stream-json traces: result stability "
        "(success, pass@k, pass^k), path stability (tool mix JSD, order and action edit distance, "
        "resource spread), strategy groups, and conformance to an optional process contract.",
    )
    cons_p.add_argument("traces", nargs="*", help="Traces of one arm (or use --arm)")
    cons_p.add_argument("--arm", action="append", metavar="LABEL=GLOB",
                        help="An arm to compare, e.g. no-skill='runs/base/*.jsonl'; repeatable. A directory "
                        "the glob cannot list is an error")
    cons_p.add_argument("--outcomes", metavar="JSON",
                        help="Verifier verdicts, trace -> true/false; without it a run passes "
                        "when the harness ended cleanly, which is not task success")
    cons_p.add_argument("--contract", metavar="YAML",
                        help="Process contract: named actions and rules (requires, forbids, "
                        "before, after_last, last_ok)")
    cons_p.add_argument("--threshold", type=float, default=0.34,
                        help="Max order distance of collapsed paths within one strategy (default 0.34)")
    cons_p.add_argument("--shell", choices=("split", "call"), default="split",
                        help="split (default): one step per chained shell command, shell writes "
                        "count as edits; call: one step per tool call")
    cons_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the profiles under data)")
    cons_p.set_defaults(func=cmd_context_consistency, emits_cli_output=True, cli_kind="trace consistency")

    pre_p = trace_sub.add_parser(
        "prefilter",
        help="Which rules of an AGENTS.md or CLAUDE.md the sessions triggered, acted on and were "
        "corrected on, read from Claude Code session logs: a ranked list of candidates for "
        "ablation, not verdicts. No LLM call.",
    )
    pre_p.add_argument("guidance", help="The guidance file whose rules are measured (AGENTS.md, CLAUDE.md)")
    pre_p.add_argument("sessions", nargs="+",
                       help="Claude Code session logs (`~/.claude/projects/<project>/*.jsonl`); a quoted glob expands")
    pre_p.add_argument("--window", type=positive_int, default=10,
                       help="Events either side of a trigger that count as acting on it, and after it for a "
                       "correction (default 10)")
    pre_p.add_argument("--min-sessions", type=positive_int, default=5,
                       help="Fewer sessions than this: no candidates are ranked (default 5)")
    pre_p.add_argument("--rare-max", type=non_negative_int, default=3,
                       help="A rule triggered in at most this many sessions is rare: listed, not ranked (default 3)")
    pre_p.add_argument("--in-use-rate", type=unit_interval, default=0.2,
                       help="A rule triggered in at least this share of sessions is in use, not a candidate (default 0.2)")
    pre_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the full report under data)")
    pre_p.set_defaults(func=cmd_context_prefilter, emits_cli_output=True, cli_kind="trace prefilter")
