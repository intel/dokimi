# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""CLI for memory snapshots and the staged Dream lifecycle."""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser, Namespace, _SubParsersAction
from pathlib import Path

from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

_KIND = "memory dream"


def cmd_ingest(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.memory import inventory

    inventory.check_output(args.out, args.source)
    snapshot = inventory.ingest(args.adapter, args.source)
    inventory.save("memory_snapshot", args.out, {"adapter": args.adapter, "snapshot": snapshot})
    info = {"path": str(args.out), "sha256": snapshot["sha256"], "files": len(snapshot["notes"])}
    if args.json:
        cli_output.emit_leaf("memory ingest", info)
    else:
        print(f"Saved {info['files']} notes to {args.out} ({snapshot['sha256']})")


def _preview(args: Namespace, prompt: str, summary: dict) -> bool:
    from dokimi import cli_output, spend_preview
    from dokimi.memory.dream import SYSTEM

    if args.max_usd is None and not args.dry_run:
        return False
    estimate = spend_preview.price_calls([SYSTEM + prompt], args.model, args.provider, args.max_output_tokens)
    refusal = spend_preview.cap_refusal(args.max_usd, estimate, provider=args.provider)
    if args.dry_run or refusal:
        if args.json:
            cli_output.emit_estimate(_KIND, {**summary, "estimate": estimate, "refusal": refusal},
                                     cap_usd=args.max_usd, refusal=None if args.dry_run else refusal)
        else:
            print(spend_preview.estimate_line(estimate))
            if refusal:
                print(refusal, file=sys.stderr)
        if refusal and not args.dry_run:
            sys.exit(EXIT_INCONCLUSIVE)
        return True
    return False


def _make_proposal(args: Namespace, prompt: str, notes, brief, summary: dict):
    from dokimi import cli_output
    from dokimi.llm import LLM
    from dokimi.memory import dream
    from dokimi.spend import Spend

    llm = LLM(args.model, provider=args.provider, max_retries=0)
    reply = llm.chat([{"role": "system", "content": dream.SYSTEM}, {"role": "user", "content": prompt}],
                     max_tokens=args.max_output_tokens)
    spend = Spend.of([reply.usage])
    cost = cli_output.cost_from_spend(spend, cap_usd=args.max_usd)
    try:
        if reply.truncated or not reply.text:
            raise dream.ReviewError("the model returned an empty or truncated proposal; for a longer rewrite, "
                                    "increase --max-output-tokens within the model limit")
        candidate, operations = dream.proposal(reply.text, notes, brief)
    except dream.ReviewError as exc:
        _verdict(args, _KIND, summary, str(exc), cost=cost)
        raise AssertionError("invalid proposal must fail") from exc
    model = reply.model_id or args.model
    totals = {"calls": spend.calls, "input_tokens": spend.prompt_tokens, "output_tokens": spend.completion_tokens,
              "cost_usd": spend.usd}
    return candidate, operations, model, cost, totals


def _verdict(args: Namespace, kind: str, data: dict, reason: str | None = None, **fields) -> None:
    from dokimi import cli_output

    if args.json:
        cli_output.emit_leaf(kind, data, status="failed" if reason else "complete",
                             verdict="fail" if reason else "pass", reason=reason, **fields)
    elif reason:
        print(reason, file=sys.stderr)
    if reason:
        sys.exit(EXIT_FAILURE)


def _report_paid_failure(args: Namespace, kind: str, exc: Exception, cost: dict) -> None:
    from dokimi import cli_output

    if args.json and cost["calls"]:
        cli_output.emit(cli_output.write_failure_document(
            kind, exc, cost, help_argv=cli_output.input_help_argv(args)))


def _prepare(args: Namespace, current, previous):
    from dokimi.memory import dream
    from dokimi.memory.snapshots import build_brief, compare, read_event, read_protection

    event = read_event(args.event, current) if args.event is not None else None
    if event is not None and event.get("scope") is not None and "MEMORY.md" in current:
        event["scope"] = sorted(set(event.get("scope") or ()) | {"MEMORY.md"})
    brief = build_brief(args.snapshot, current, compare(previous, current), event)
    seen = dream.observed(args.snapshot, args.log, args.memory_root)
    pinned = read_protection(args.protect, current) if args.protect is not None else []
    observed_paths = (set(seen) & current.keys()) - {"MEMORY.md"}
    return brief, sorted(set(pinned) | observed_paths)


def cmd_dream(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.memory import dream, ground, inventory
    from dokimi.memory.snapshots import read_snapshot

    if args.out is None and not args.dry_run:
        raise InputError("--out is required to save a Dream proposal")
    if args.min_index_growth_bytes is not None and args.previous is None:
        raise InputError("--min-index-growth-bytes requires --previous")
    if args.out is not None:
        inventory.check_output(args.out, args.snapshot, *([args.previous] if args.previous is not None else []))
    dream.store_at(args.snapshot)
    notes = read_snapshot(args.snapshot)
    source = inventory.snapshot(notes)
    previous = inventory.baseline(args.previous) if args.previous is not None else notes
    previous_digest = inventory.snapshot(previous)["sha256"] if args.previous is not None else source["sha256"]
    growth = len(notes.get("MEMORY.md", b"")) - len(previous.get("MEMORY.md", b""))
    if args.min_index_growth_bytes is not None and not dream.meets_index_growth(growth, args.min_index_growth_bytes):
        if args.json:
            cli_output.emit_leaf(_KIND, {"skipped": True, "index_growth_bytes": growth})
        else:
            print(f"Skipped Dream. Index grew by {growth} bytes.")
        return
    brief, protected = _prepare(args, notes, previous)
    ground.repository_head(args.repo)
    detail = {key: brief[key] for key in ("mode", "reason", "file_count", "payload_bytes")}
    summary = {"brief": detail, "index_growth_bytes": growth, "protected_paths": protected}
    prompt = json.dumps(brief, ensure_ascii=False)
    if _preview(args, prompt, summary):
        return
    candidate, operations, model, cost, totals = _make_proposal(args, prompt, notes, brief, summary)
    try:
        report = dream.assess(notes, inventory.unpack(candidate), protected, args.repo, args.gh, None)
        plan = {**summary, "before": source, "after": candidate, "operations": operations,
                "report": report, "model": model, "provider": args.provider, "usage": totals,
                "max_output_tokens": args.max_output_tokens,
                "baseline_sha256": previous_digest, "evidence_sha256": dream.evidence_sha256(brief)}
        inventory.save("memory_dream", args.out, plan)
        patch = dream.patch(source, candidate)
    except Exception as exc:
        _report_paid_failure(args, _KIND, exc, cost)
        raise
    if not args.json:
        print(f"Saved Dream proposal to {args.out}")
        print(patch, end="")
        print(f"Protected notes: {len(protected)}. New lint failures: {len(report['new_lint_failures'])}.")
        print(f"Grounding: {report['ground']['counts']}")
    _verdict(args, _KIND, {**summary, "path": str(args.out), "model": model, "operations": operations,
                           "patch": patch, "report": report},
             "Dream proposal requires review" if report["needs_review"] else None, cost=cost)


def cmd_publish(args: Namespace) -> None:
    from dokimi import artifacts, cli_output
    from dokimi.memory import dream, inventory, publish, recall

    plan = artifacts.load_artifact("memory_dream", args.plan)
    before, after = (inventory.unpack(plan[key]) for key in ("before", "after"))
    protected = plan["protected_paths"]
    if set(protected) - before.keys():
        raise InputError("the plan protects notes absent from its original snapshot")
    rollback = args.action == "rollback"
    if not rollback:
        trial = recall.approved_evidence(args.probe_recording, plan) if args.probe_recording else None
        report = dream.assess(before, after, protected, args.repo, args.gh, trial)
        if plan["report"]["needs_review"] or report["needs_review"]:
            _verdict(args, "memory apply", {**report, "plan_needs_review": plan["report"]["needs_review"]},
                     "Dream proposal requires review")
            return
        if trial and not any(row["arms"]["before"]["recalled"] and row["arms"]["before"]["task_passed"]
                             for row in trial["trials"]):
            reason = "the original session never passed both recall and task on a trial"
            if args.json:
                cli_output.emit_leaf("memory apply", {"changed": False, "probe": trial},
                                     verdict="inconclusive", reason=reason)
            else:
                print(reason, file=sys.stderr)
            sys.exit(EXIT_INCONCLUSIVE)
    kind = f"memory {args.action}"
    source, target = (after, before) if rollback else (before, after)
    try:
        changed = publish.publish(args.snapshot, source, target)
    except publish.PublishConflict as exc:
        _verdict(args, kind, {"changed": False}, str(exc))
        return
    except OSError as exc:
        raise InputError(f"cannot update {args.snapshot}: {exc}") from exc
    if not args.json:
        action = "Rolled back" if rollback else "Applied"
        print(f"{action} {args.plan} at {args.snapshot}" if changed else "Memory already matches the requested snapshot.")
    _verdict(args, kind, {"changed": changed, "path": args.snapshot})


def cmd_recall(args: Namespace) -> None:
    from dokimi import cli_output
    from dokimi.llm import LLM
    from dokimi.memory import inventory, probe, recall
    from dokimi.spend import SpendCap, SpendCapReached

    inventory.check_output(args.out, args.full_plan, args.scoped_plan, args.cases)
    views = recall.matched_plans(args.full_plan, args.scoped_plan)
    cases = recall.cases_from(args.cases)
    llm = LLM(args.model, provider=args.provider, max_retries=0)
    cap = SpendCap(args.max_usd, measure_less="use fewer cases or turns")
    try:
        recording = recall.record(views, cases, llm, args.max_turns, cap)
        inventory.save("memory_probe", args.out, recording)
        report = probe.score(recording, str(args.out))
    except SpendCapReached as exc:
        stop = SystemExit(EXIT_INCONCLUSIVE)
        if args.json:
            cli_output.emit(cli_output.stop_document("memory recall", None, stop, reason=str(exc),
                                                     cost=cli_output.cost_from_spend(cap, cap_usd=args.max_usd)))
        else:
            print(str(exc), file=sys.stderr)
        raise stop from exc
    except Exception as exc:
        _report_paid_failure(args, "memory recall", exc, cli_output.cost_from_spend(cap, cap_usd=args.max_usd))
        raise
    if not args.json:
        print(f"Saved {report['trial_count']} matched recall trials to {args.out}")
        for arm, counts in report["arms"].items():
            print(f"{arm}: {counts['recalled']} recalled, {counts['task_passed']} task passes")
    else:
        cli_output.emit_leaf("memory recall", {"path": str(args.out), "report": report},
                             cost=cli_output.cost_from_spend(cap, cap_usd=args.max_usd))


def _ground_flags(parser: ArgumentParser) -> None:
    parser.add_argument("--repo", type=Path, help="Check explicit Git paths and commits against this checkout")
    parser.add_argument("--gh", action="store_true", help="Check explicit GitHub issue and PR URLs")


def _json_leaf(parser: ArgumentParser, name: str, command) -> None:
    parser.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=command, cli_kind=f"memory {name}", emits_cli_output=True)


def register(sub: _SubParsersAction[ArgumentParser]) -> None:
    from dokimi.cli_model_ref import add_model_flag
    from dokimi.cli_types import positive_int, positive_usd
    from dokimi.llm import ANSWER_PROVIDERS
    from dokimi.llm_cli import BACKENDS

    ingest = sub.add_parser("ingest", help="Export an agent's local memory as a versioned snapshot.")
    ingest.add_argument("adapter", choices=("claude-code", "openclaw", "letta"), help="Local memory format")
    ingest.add_argument("source", help="Memory/workspace directory or a Letta core-memory JSON export")
    ingest.add_argument("--out", type=Path, required=True, help="New private memory_snapshot.v1 JSON file")
    _json_leaf(ingest, "ingest", cmd_ingest)

    dream = sub.add_parser("dream", help="Propose and check consolidation on a frozen copy of Claude Code memory.")
    dream.add_argument("snapshot", help="Claude Code memory directory")
    dream.add_argument("--previous", help="Earlier directory or Claude Code memory_snapshot.v1 export")
    dream.add_argument("--event", help="JSON with session evidence and its optional dependency scope")
    dream.add_argument("--protect", help="JSON array of source note paths to protect")
    dream.add_argument("--log", action="append", default=[], help="Claude Code JSONL log (repeat to protect observed notes)")
    dream.add_argument("--memory-root", help="Absolute origin of the copied snapshot named in session logs")
    dream.add_argument("--min-index-growth-bytes", type=positive_int, help="Skip until the index grows by this many bytes")
    dream.add_argument("--out", type=Path, help="New private memory_dream.v1 proposal file")
    dream.add_argument("--max-output-tokens", type=positive_int, metavar="N", default=4096,
                       help="API model reply budget for Dream operations including rewritten notes (default 4096)")
    dream.add_argument("--dry-run", action="store_true", help="Estimate without calling a model or writing a proposal")
    dream.add_argument("--max-usd", type=positive_usd, help="Refuse if the estimated call costs more than this amount")
    add_model_flag(dream, "--model", dest="model", provider_dest="provider", providers=ANSWER_PROVIDERS,
                   default_model=None, default_provider="anthropic", required=True, help="Model for the Dream proposal")
    _ground_flags(dream)
    _json_leaf(dream, "dream", cmd_dream)

    recall = sub.add_parser("recall", help="Run matched fresh recall cases against two Dream proposals.")
    recall.add_argument("full_plan", help="Saved Dream proposal made with full context")
    recall.add_argument("scoped_plan", help="Saved Dream proposal made with scoped context")
    recall.add_argument("cases", help="JSON array of recall cases with expected facts and outputs")
    recall.add_argument("--out", type=Path, required=True, help="New private memory_probe.v1 JSON file")
    recall.add_argument("--max-usd", type=positive_usd, help="Budget for the matched model calls")
    recall.add_argument("--max-turns", type=positive_int, default=4, help="Maximum model calls per case and snapshot")
    add_model_flag(recall, "--model", dest="model", provider_dest="provider",
                   providers=tuple(provider for provider in ANSWER_PROVIDERS if provider not in BACKENDS),
                   default_model=None, default_provider="anthropic", required=True, help="API model for recall")
    _json_leaf(recall, "recall", cmd_recall)

    for name in ("apply", "rollback"):
        command = sub.add_parser(name, help=f"Explicitly {name} a saved Dream proposal with a snapshot check.")
        command.add_argument("snapshot", help="Live Claude Code memory directory")
        command.add_argument("plan", help="Saved memory_dream.v1 proposal JSON file")
        if name == "apply":
            command.add_argument("--probe-recording", help="Optional matched memory_probe.v1 recording for this proposal")
            _ground_flags(command)
        command.set_defaults(action=name)
        _json_leaf(command, name, cmd_publish)
