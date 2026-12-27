# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scan and replay AI recommendations for the AI-Ready checklist."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact, stamp
from dokimi.commands._output import check_artifact_output, exit_on_unwritable
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.files import InputError
from dokimi.spend_preview import cap_refusal

if TYPE_CHECKING:
    from dokimi.scorecard.choice import RunCap


def _publish(args: argparse.Namespace, data: dict[str, Any], kind: str, *, spend: RunCap | None = None) -> None:
    if args.out:
        with exit_on_unwritable(args.out):
            payload = save_artifact("choice_scan", data, args.out)
    else:
        payload = stamp("choice_scan", data)
    stopped = payload.get("partial")
    unavailable = stopped is not None or any(payload["scores"][mode]["status"] != "COMPLETE" for mode in args.mode)
    if args.json:
        cost = (cli_output.cost_of(spent_usd=spend.spent_usd, calls=spend.calls, priced=not spend.unpriced_calls,
                                   cap_usd=getattr(args, "max_usd", None), by_role=spend.by_role())
                if spend is not None and spend.calls else None)
        if stopped is not None:  # a spend cap stopped the run: the answers made are in --out, the document says why
            cli_output.emit(cli_output.stop_document(
                kind, payload, SystemExit(EXIT_INCONCLUSIVE), limit_code=cli_output.limit_code_of(payload),
                reason=stopped["message"], cost=cost, artifacts={"out": str(args.out)} if args.out else None))
        else:
            cli_output.emit_leaf(kind, payload, status="partial" if unavailable else "complete", cost=cost)
    else:
        for mode, row in payload["scores"].items():
            state = f"{row['choice']:.1f}/10 ({row['answers']} answers)" if row["choice"] is not None else row["status"]
            print(f"{mode} Choice {state}")
        if unmatched := payload.get("unmatched_human_reviews"):
            print(f"Unmatched human review IDs: {', '.join(unmatched)}", file=sys.stderr)
        if stopped is not None:
            print(f"Stopped: {stopped['message']}; {stopped['answers_done']} of {stopped['answers_planned']} "
                  f"answers were made{f' and are in {args.out}' if args.out else ''}", file=sys.stderr)
    if unavailable:
        sys.exit(EXIT_INCONCLUSIVE)


def _choice(args: argparse.Namespace) -> None:
    from dokimi.mcp.context7 import index_observation, index_path
    from dokimi.novelty.cost import usd_cap_refusal
    from dokimi.scorecard.choice import Scan, model_route

    key = _input_artifact("answer_key", args.answer_key)
    notes = _notes(args.notes)
    if not args.dry_run:
        _check_output(args.out, [p for p in (args.answer_key, args.notes) if p is not None])
    web, web_keys = _web_config(args.web_route or [], args.web_key_env or [])
    models = list(dict.fromkeys(args.model))
    if model_route(*args.judge) in {model_route(*pair) for pair in models}:
        raise InputError("use a different provider/model for the Choice judge")
    index = index_path(args.context7_index) if args.context7_index else None
    args.mode = list(dict.fromkeys(args.mode or ["training", "web"]))
    if refusal := usd_cap_refusal(args.max_usd, [provider for provider, _ in (*models, args.judge)]):
        raise InputError(refusal)
    scan = Scan(key, models, args.judge, args.mode, args.reps, web,
                web_keys, args.human_sample, notes, args.max_usd, args.max_calls)
    if args.dry_run or args.max_usd is not None:
        planned = scan.planned_calls()
        preview = _preview(scan, args.max_usd) if args.max_usd is not None else None
        if args.dry_run:
            _print_dry_run(args, planned, preview)
            return
        if preview is not None:
            _hold_to_cap(args, planned, preview)
    data, spend = scan.run_with_spend()
    if index:
        data["freshness"]["Context7"] = index_observation(index)
    _publish(args, data, "scan choice", spend=spend)


def _preview(scan: Any, max_usd: float) -> dict[str, Any]:
    """The list-price estimates of the planned calls and what ``--max-usd`` makes of them before the first call.

    ``refusal`` says why the run does not start; ``may_stop`` that only the long-answer figure is over the cap.
    """
    estimate = scan.priced_estimate()
    may_stop = False
    if estimate["web_answers_unpriced"]:
        refusal: str | None = (f"--max-usd {max_usd:g} cannot be enforced on web-search answers: a web search reports "
                               "no price. Cap the scan with --max-calls N, or scan --mode training")
    else:
        refusal = cap_refusal(max_usd, estimate)
        if refusal is None:
            may_stop = estimate["usd_high"] > max_usd
        elif estimate["usd"] is not None:
            refusal = f"{refusal}. Estimate: {_figures(estimate)}"
    return {**estimate, "refusal": refusal, "may_stop": may_stop}


def _figures(estimate: dict[str, Any]) -> str:
    """Both estimates with the reply lengths each assumes, never one figure as the cost."""
    return (f"~${estimate['usd']:.6f} at list prices for answers of {estimate['assumed_answer_tokens']} tokens "
            f"(judge reply {estimate['assumed_judge_tokens']}), ~${estimate['usd_high']:.6f} for answers of "
            f"{estimate['assumed_answer_tokens_high']} tokens (judge reply {estimate['assumed_judge_tokens_high']}). "
            "These are assumptions, not a bound: the real cost depends on the length of the answers")


def _hold_to_cap(args: argparse.Namespace, planned: dict[str, int], preview: dict[str, Any]) -> None:
    """Refuse the run, or warn that the cap may stop it, before the first call."""
    if preview["refusal"]:
        _refuse(args, planned, preview)
    if preview["may_stop"]:
        print(f"Warning: the run may stop part of the way through at --max-usd {args.max_usd:g} (exit 3, the answers "
              f"made are kept). Estimate: {_figures(preview)}", file=sys.stderr)


def _plan_document(planned: dict[str, int], preview: dict[str, Any] | None) -> dict[str, Any]:
    if preview is None:
        return {"planned_calls": planned}
    return {"planned_calls": planned, "estimate": {k: v for k, v in preview.items() if k not in ("refusal", "may_stop")},
            "refusal": preview["refusal"]}


def _print_dry_run(args: argparse.Namespace, planned: dict[str, int], preview: dict[str, Any] | None) -> None:
    if args.json:
        cli_output.emit_estimate("scan choice", _plan_document(planned, preview), cap_usd=args.max_usd)
        return
    print(f"Planned calls before retries: {planned['training_answers']} training answers, "
          f"{planned['web_answers']} web answers, up to {planned['judge_calls_at_most']} judge calls.")
    if preview is not None:
        print(f"Estimate: {_figures(preview) if preview['usd'] is not None else 'no list price for every planned call'}")
        print(_real_run_line(args.max_usd, preview))


def _real_run_line(max_usd: float, preview: dict[str, Any]) -> str:
    if preview["refusal"]:
        return f"Real run: refused before the first call (exit 3): {preview['refusal']}"
    if preview["may_stop"]:
        return (f"Real run: starts, but may stop mid-run: the long-answer figure is over --max-usd {max_usd:g} "
                "(a stop exits 3 and keeps the answers made)")
    return (f"Real run: within --max-usd {max_usd:g}; the cap is still checked before each call "
            "(a stop exits 3 and keeps the answers made)")


def _refuse(args: argparse.Namespace, planned: dict[str, int], preview: dict[str, Any]) -> NoReturn:
    """Exit 3 before any call: the planned calls cannot be held to ``--max-usd``."""
    if args.json:
        cli_output.emit_estimate("scan choice", _plan_document(planned, preview), cap_usd=args.max_usd,
                                 refusal=preview["refusal"])
    else:
        print(f"Error: {preview['refusal']}; no call was made", file=sys.stderr)
    sys.exit(EXIT_INCONCLUSIVE)


def _web_config(routes: list[tuple[str, str]], key_envs: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    from dokimi.scorecard.web import check_route

    web = dict(routes)
    if len(web) != len(routes):
        raise InputError("repeat --web-route only for different providers")
    for url in web.values():
        check_route(url)
    return web, _web_keys(web, key_envs)


def _web_keys(routes: dict[str, str], values: list[str]) -> dict[str, str]:
    if len(routes) == 1 and len(values) == 1 and "=" not in values[0] and values[0]:
        return {next(iter(routes)): values[0]}
    keys: dict[str, str] = {}
    for value in values:
        provider, sep, name = value.partition("=")
        if not sep or provider not in routes or not name or "=" in name or provider in keys:
            raise InputError("--web-key-env needs one PROVIDER=ENV entry per configured route")
        keys[provider] = name
    missing = routes.keys() - keys.keys()
    if missing == {"openai"}:
        keys["openai"] = "OPENAI_API_KEY"
    elif missing:
        raise InputError(f"set --web-key-env PROVIDER=ENV for {', '.join(sorted(missing - {'openai'}))}")
    return keys


def _check_output(out: Path | None, sources: list[Path]) -> None:
    if out is None:
        return
    targets = (out, out.with_name(out.name + ".rejected")) if out.name else (out,)
    for target in targets:
        try:
            if any(target.resolve() == source.resolve() or
                   (target.exists() and source.exists() and target.samefile(source)) for source in sources):
                raise InputError("--out would overwrite a Choice input")
        except (OSError, RuntimeError) as exc:
            raise InputError(f"cannot resolve --out: {exc}") from exc
    check_artifact_output(str(out))


def _input_artifact(kind: str, path: Path) -> dict[str, Any]:
    try:
        return load_artifact(kind, path)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        raise InputError(f"cannot read {kind} {path}: {exc}") from exc


def _notes(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        raise InputError(f"cannot read Choice notes {path}: {exc}") from exc
    if not isinstance(value, dict) or any(not isinstance(v, dict) for v in value.values()):
        raise InputError(f"{path}: Choice notes need objects")
    if any(not isinstance(verdict, bool) for verdict in value.get("human_reviews", {}).values()):
        raise InputError(f"{path}: human_reviews values must be boolean Current-Path verdicts")
    for name, rec in value.get("freshness", {}).items():
        try:
            date.fromisoformat(rec["updated"])
        except (ValueError, TypeError, KeyError) as exc:
            raise InputError(f"{path}: freshness.{name}.updated must be an ISO date (YYYY-MM-DD)") from exc
    return value


def _review(args: argparse.Namespace) -> None:
    from dokimi.scorecard.choice import review_saved

    _check_output(args.out, [args.scan, args.notes])
    data = _input_artifact("choice_scan", args.scan)
    notes = _notes(args.notes)
    try:
        result = review_saved(data, notes)
    except (ValueError, TypeError, KeyError) as exc:
        raise InputError(f"cannot review Choice scan {args.scan}: {exc}") from exc
    args.mode = list(dict.fromkeys(row["mode"] for row in result["answers"]))
    _publish(args, result, "scan review")


def _replay(args: argparse.Namespace) -> None:
    from dokimi.scorecard.pilot_choice import archive_source, replay_choice

    _check_output(args.out, [archive_source(args.archive, args.profile)])
    try:
        data = replay_choice(args.archive.resolve(), args.profile)
    except (ValueError, OSError, RuntimeError, TypeError, KeyError) as exc:
        raise InputError(f"cannot read Choice pilot archive {args.archive}: {exc}") from exc
    args.mode = ["training"]
    _publish(args, data, "scan replay")


def _pair(value: str, separator: str) -> tuple[str, str]:
    first, sep, second = value.partition(separator)
    if not first or not sep or not second:
        raise argparse.ArgumentTypeError(f"expected two values separated by {separator}")
    return first, second


def register(sub, positive_int) -> None:
    from dokimi.commands.novelty_run import add_spend_cap

    scan = sub.add_parser("scan", help="Measure product visibility across AI assistants")
    leaves = scan.add_subparsers(dest="scan_cmd", required=True)
    live = leaves.add_parser("choice", help="Scan training-only and web-search recommendations with a judge",
                             description="[paid] Exit 0 on completed requested modes, 2 for invalid input, "
                                         "or 3 for missing or inconclusive evidence. Before its first call "
                                         "--max-usd is compared with two list-price estimates, for answers of 400 and "
                                         "of 2000 tokens (assumptions, not a bound): the lower one over the cap "
                                         "refuses the run (exit 3), only the higher one over it warns that the run "
                                         "may stop mid-run.")
    cli_flags.add(live, "visibility", "--answer-key", required=True, type=Path, help="Product owner's current answer_key.v1 record")
    cli_flags.add(live, "model", "--model", required=True, action="append", type=lambda value: _pair(value, "/"),
                  metavar="PROVIDER/MODEL", help="Answering model. Repeat to scan multiple models.")
    cli_flags.add(live, "role_models", "--judge", required=True, type=lambda value: _pair(value, "/"),
                  metavar="PROVIDER/MODEL", help="Independent model for grading the recommendation.")
    live.add_argument("--mode", choices=("training", "web"), action="append", help="Run either or both modes (default: both)")
    cli_flags.add(live, "reps", "--reps", type=positive_int, default=3, help="Independent draws per phrasing and model (default: 3)")
    cli_flags.add(live, "visibility", "--web-route", action="append", type=lambda value: _pair(value, "="),
                  metavar="PROVIDER=URL", help="HTTPS Responses endpoint supporting the web_search tool for this provider")
    cli_flags.add(live, "visibility", "--web-key-env", action="append", metavar="PROVIDER=ENV",
                  help="Variable holding this provider's web route credential (OpenAI defaults to OPENAI_API_KEY)")
    cli_flags.add(live, "visibility", "--human-sample", type=positive_int, default=10,
                  help="Number of judged answer ids selected for human review")
    cli_flags.add(live, "visibility", "--notes", type=Path, help="Human verdicts, page fixes, content plans and index freshness")
    cli_flags.add(live, "visibility", "--context7-index",
                  help="Look up the exact Context7 index path and record its last update date")
    add_spend_cap(live)
    cli_flags.add(live, "dry_run", "--dry-run", action="store_true",
                  help="Show model and web call counts before retries; with --max-usd also estimates for assumed "
                       "short and long answers")
    cli_flags.add(live, "output", "--out", type=Path, help="Write the choice_scan.v1 evidence and response traces")
    cli_flags.add(live, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    live.set_defaults(func=_choice, emits_cli_output=True, cli_kind="scan choice")
    review = leaves.add_parser("review", help="Apply human verdicts to a saved live Choice scan",
                               description="[free] Recalculate Choice from saved answers and human verdicts.")
    review.add_argument("scan", type=Path, help="Saved live choice_scan.v1 artifact")
    cli_flags.add(review, "visibility", "--notes", required=True, type=Path, help="Human verdicts keyed by answer ID")
    cli_flags.add(review, "output", "--out", type=Path, help="Write updated Choice evidence")
    cli_flags.add(review, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    review.set_defaults(func=_review, emits_cli_output=True, cli_kind="scan review")
    replay = leaves.add_parser("replay", help="Recalculate historical Choice without model calls",
                               description="[free] Exit 0 on usable training evidence, 2 for invalid pilot data, "
                                           "or 3 when the archive has inconclusive evidence.")
    replay.add_argument("archive", type=Path, help="Round 2 pilot archive directory")
    cli_flags.add(replay, "coding_agent", "--profile", choices=("sklearnex", "toolkit-manager"), required=True,
                  help="Product profile in the November pilot archive")
    cli_flags.add(replay, "output", "--out", type=Path, help="Write the replay evidence")
    cli_flags.add(replay, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    replay.set_defaults(func=_replay, emits_cli_output=True, cli_kind="scan replay")
