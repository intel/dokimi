# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""CLI for release contracts and AX scans."""

import argparse
import math
from pathlib import Path

from dokimi import artifacts, cli_output
from dokimi.cli_model_ref import add_model_flag
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.gate.delivery import evaluate
from dokimi.llm import ANSWER_PROVIDERS
from dokimi.harnesses.delivery import run
from dokimi.report.delivery import render
from dokimi.files import InputError


def _cost_summary(observations: list[dict]) -> dict:
    calls = 0
    priced = 0
    spent = 0.0
    for row in observations:
        if not row.get("model_calls"):
            continue
        calls += 1
        value = row.get("cost_usd")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            continue
        try:
            total = spent + value
        except OverflowError:
            continue
        if math.isfinite(total):
            spent = total
            priced += 1
    return {"calls": calls, "spent_usd": spent, "priced": priced == calls if calls else None}


def command(args: argparse.Namespace) -> None:
    if args.mode == "report":
        data = artifacts.load_artifact("delivery", args.result)
        if data["mode"] == "release":
            data["summary"] = evaluate(data["required"], data["identity"], data["observations"])
    else:
        try:
            data = run(args)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise InputError(f"invalid delivery inputs: {exc}") from exc
        data = artifacts.save_artifact("delivery", data, args.out)
    summary = data["summary"]
    verdict = summary.get("verdict")
    if args.json:
        cost = _cost_summary(data["observations"])
        if args.mode == "report":
            for row in data["observations"]:
                # A valid JSON exponent can decode to infinity, which JSON output cannot represent.
                value = row.get("cost_usd")
                if isinstance(value, float) and not math.isfinite(value):
                    row["cost_usd"] = None
        cli_output.emit(
            cli_output.envelope(
                args.cli_kind,
                data=data,
                run_id=data.get("run_id"),
                cost=cost,
                verdict=verdict.lower() if verdict else None,
                status="partial"
                if summary.get("partial") or verdict == "INCONCLUSIVE"
                else "complete",
            )
        )
    else:
        print(render(data), end="")
    if verdict == "FAIL":
        raise SystemExit(EXIT_FAILURE)
    if verdict == "INCONCLUSIVE" or summary.get("partial"):
        raise SystemExit(EXIT_INCONCLUSIVE)


_DELIVERY_PATH_HELP = {
    "manifest": "Delivery manifest JSON: the artifact, image, platform, docs snapshot and profile",
    "tasks": "Task catalog JSON that the profile's tasks are drawn from",
    "policy": "Release policy JSON: the checks each profile requires",
    "corpus": "Saved external source corpus JSON to replay",
    "out": "Where to write the delivery result JSON",
}


def register(sub: argparse._SubParsersAction) -> None:
    group = sub.add_parser("delivery", help="Evaluate a shipped product from a consumer workspace")
    leaves = group.add_subparsers(dest="mode", required=True)
    for mode, help_text in [
        ("release", "Check required delivery contracts"),
        ("scan", "Replay paired source snapshots"),
        ("report", "Read a saved delivery result"),
    ]:
        parser = leaves.add_parser(mode, help=help_text)
        parser.set_defaults(func=command, cli_kind=f"delivery {mode}", emits_cli_output=True)
        parser.add_argument("--json", action="store_true",
                            help="Print the cli_output.v1 envelope on stdout instead of the report")
        if mode == "report":
            parser.add_argument("result", type=Path,
                                help="Saved delivery result JSON (from release or scan --out)")
            continue
        for flag in ("manifest", "tasks", "policy" if mode == "release" else "corpus", "out"):
            parser.add_argument("--" + flag, required=True, type=Path, help=_DELIVERY_PATH_HELP[flag])
        if mode == "scan":
            adapter = parser.add_mutually_exclusive_group(required=True)
            add_model_flag(adapter, "--model", dest="model", provider_dest="provider",
                           providers=ANSWER_PROVIDERS, default_model=None, default_provider="openai",
                           help="Pinned model for a one-turn shell consumer")
            adapter.add_argument(
                "--fixture",
                action="store_true",
                help="Use recorded responses from the task catalog",
            )
