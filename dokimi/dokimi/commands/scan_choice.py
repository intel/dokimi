# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scan and replay AI recommendations for the AI-Ready checklist."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact, stamp
from dokimi.commands._output import check_artifact_output, exit_on_unwritable
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.files import InputError


def _publish(args: argparse.Namespace, data: dict[str, Any], kind: str) -> None:
    if args.out:
        with exit_on_unwritable(args.out):
            payload = save_artifact("choice_scan", data, args.out)
    else:
        payload = stamp("choice_scan", data)
    unavailable = any(payload["scores"][mode]["status"] != "COMPLETE" for mode in getattr(args, "mode", []) or [])
    if args.json:
        cli_output.emit_leaf(kind, payload, status="partial" if unavailable else "complete")
    else:
        for mode, row in payload["scores"].items():
            state = f"{row['choice']:.1f}/10 ({row['answers']} answers)" if row["choice"] is not None else row["status"]
            print(f"{mode} Choice {state}")
    if unavailable:
        sys.exit(EXIT_INCONCLUSIVE)


def _choice(args: argparse.Namespace) -> None:
    from dokimi.scorecard.choice import Scan
    from dokimi.scorecard.web import public_url

    try:
        key = load_artifact("answer_key", args.answer_key)
        notes = _notes(args.notes)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        raise InputError(f"cannot read Choice inputs ({type(exc).__name__})") from exc
    if args.out and args.out.resolve() in {args.answer_key.resolve(), args.notes.resolve() if args.notes else None}:
        raise InputError("--out would overwrite a Choice input")
    web = dict(args.web_route or [])
    if any(public_url(url) != url for url in web.values()):
        raise InputError("web route URLs must omit credentials, query and fragment")
    if args.judge in args.model:
        raise InputError("use a different provider/model for the Choice judge")
    if args.out:
        check_artifact_output(str(args.out))
    args.mode = list(dict.fromkeys(args.mode or ["training", "web"]))
    scan = Scan(key, list(dict.fromkeys(args.model)), args.judge, args.mode, args.reps, web,
                args.web_key_env, args.human_sample, notes)
    _publish(args, scan.run(), "scan choice")


def _notes(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or any(not isinstance(v, dict) for v in value.values()):
        raise ValueError("scan notes need objects")
    for rec in value.get("freshness", {}).values():
        date.fromisoformat(rec["updated"])
    return value


def _replay(args: argparse.Namespace) -> None:
    from dokimi.scorecard.pilot_choice import replay_choice

    try:
        data = replay_choice(args.archive.resolve(), args.profile)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        raise InputError(f"cannot read Choice pilot archive ({type(exc).__name__})") from exc
    _publish(args, data, "scan replay")


def _pair(value: str, separator: str) -> tuple[str, str]:
    first, sep, second = value.partition(separator)
    if not first or not sep or not second:
        raise argparse.ArgumentTypeError(f"expected two values separated by {separator}")
    return first, second


def register(sub, positive_int) -> None:
    scan = sub.add_parser("scan", help="Measure product visibility across AI assistants")
    leaves = scan.add_subparsers(dest="scan_cmd", required=True)
    live = leaves.add_parser("choice", help="Scan training-only and web-search recommendations with a judge",
                             description="[paid] Exit 0 on completed requested modes, 2 for invalid input, "
                                         "or 3 for missing or inconclusive evidence.")
    cli_flags.add(live, "visibility", "--answer-key", required=True, type=Path, help="Product owner's current answer_key.v1 record")
    cli_flags.add(live, "model", "--model", required=True, action="append", type=lambda value: _pair(value, "/"),
                  metavar="PROVIDER/MODEL", help="Answering model. Repeat to scan multiple models.")
    cli_flags.add(live, "role_models", "--judge", required=True, type=lambda value: _pair(value, "/"),
                  metavar="PROVIDER/MODEL", help="Independent model for grading the recommendation.")
    live.add_argument("--mode", choices=("training", "web"), action="append", help="Run either or both modes (default: both)")
    cli_flags.add(live, "reps", "--reps", type=positive_int, default=3, help="Independent draws per phrasing and model (default: 3)")
    cli_flags.add(live, "visibility", "--web-route", action="append", type=lambda value: _pair(value, "="),
                  metavar="PROVIDER=URL", help="Full Responses endpoint supporting the web_search tool for this provider")
    cli_flags.add(live, "visibility", "--web-key-env", default="OPENAI_API_KEY", help="Variable holding the web route credential")
    cli_flags.add(live, "visibility", "--human-sample", type=positive_int, default=10,
                  help="Number of judged answer ids selected for human review")
    cli_flags.add(live, "visibility", "--notes", type=Path, help="Human verdicts, page fixes, content plans and index freshness")
    cli_flags.add(live, "output", "--out", type=Path, help="Write the choice_scan.v1 evidence and response traces")
    cli_flags.add(live, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    live.set_defaults(func=_choice, emits_cli_output=True, cli_kind="scan choice")
    replay = leaves.add_parser("replay", help="Recalculate historical Choice without model calls",
                               description="[free] Exit 0 on a loaded archive or 2 for invalid pilot data.")
    replay.add_argument("archive", type=Path, help="Round 2 pilot archive directory")
    cli_flags.add(replay, "coding_agent", "--profile", choices=("sklearnex", "toolkit-manager"), required=True,
                  help="Product profile in the November pilot archive")
    cli_flags.add(replay, "output", "--out", type=Path, help="Write the replay evidence")
    cli_flags.add(replay, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    replay.set_defaults(func=_replay, emits_cli_output=True, cli_kind="scan replay")
