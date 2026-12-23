# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Render a versioned AI-Ready scorecard from saved evidence."""

from __future__ import annotations

from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.commands._output import write_report_text
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.scorecard.build import Evidence, Inputs


def _evidence(kind: str, path: Path | None) -> Evidence:
    from dokimi.scorecard.build import Evidence

    return Evidence(load_artifact(kind, path), str(path.resolve())) if path else Evidence()


def _recorded(args: Namespace) -> Inputs:
    from dokimi.scorecard.build import Inputs

    if not args.product or not args.profile:
        raise InputError("supply PRODUCT and --profile with recorded evidence")
    release = _evidence("release_check", args.release)
    choice = _evidence("choice_scan", args.choice)
    for record in (release, choice):
        if record.data and record.data["product"] != args.product:
            raise InputError("product does not match the evidence")
    if release.data and release.data["profile"] != args.profile:
        raise InputError("profile does not match the release evidence")
    agents = _evidence("agent_run", args.agents)
    if agents.data.get("profile", args.profile) != args.profile:
        raise InputError("profile does not match the agent evidence")
    if args.component is not None and args.component not in choice.data.get("components", {}) and not any(
        row.get("component") == args.component for row in agents.data.get("sessions", [])
    ):
        raise InputError(f"component {args.component!r} not found in the supplied evidence")
    return Inputs(args.product, args.profile, args.component, release, _evidence("eval_coverage", args.coverage),
                  agents, choice, tuple(_evidence("choice_scan", p) for p in args.previous_choice))


def _pilot(args: Namespace) -> Inputs:
    from dokimi.agent_run.replay import replay
    from dokimi.scorecard.build import Evidence, Inputs
    from dokimi.scorecard.pilot import published_checks
    from dokimi.scorecard.pilot_choice import replay_choice

    if args.profile not in {"sklearnex", "toolkit-manager"} or any(
        (args.product, args.release, args.coverage, args.agents, args.choice, args.previous_choice)
    ):
        raise InputError("--pilot needs --profile sklearnex or toolkit-manager and no other evidence inputs")
    archive = args.pilot.resolve()
    historical, notes = published_checks(archive, args.profile)
    agents = replay(archive, args.profile)
    choice = replay_choice(archive, args.profile)
    if args.component and args.component not in choice["components"]:
        raise InputError("component not found in the pilot archive")
    profile = ("scikit-learn-intelex 2026.2.0 wheel, Windows x64 CPU" if args.profile == "sklearnex"
               else "toolkit-manager main 07081b1, Windows x64 workstation")
    return Inputs(args.profile, profile, args.component, agents=Evidence(agents, "agent-run.json"),
                  choice=Evidence(choice, "choice-scan.json"), historical=historical, notes=notes, pilot=True)


def _new_output(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise InputError("--out-dir must be a new directory") from exc
    except OSError:
        raise InputError(f"cannot create output directory {path}") from None


def _build(args: Namespace) -> None:
    from dokimi.scorecard.build import build, markdown

    if args.component == "":
        raise InputError("component label must be non-empty")
    try:
        inputs = _pilot(args) if args.pilot else _recorded(args)
        if args.findings:
            inputs = replace(inputs, findings=_evidence("findings", args.findings))
        data = build(inputs)
        report = markdown(data, directory=args.out_dir.resolve())
    except InputError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise InputError(f"could not build card from the supplied evidence ({type(exc).__name__})") from exc
    _new_output(args.out_dir)
    try:
        if args.pilot:
            save_artifact("agent_run", inputs.agents.data, args.out_dir / "agent-run.json")
            save_artifact("choice_scan", inputs.choice.data, args.out_dir / "choice-scan.json")
        write_report_text(args.out_dir / "scorecard.md", report)
        card = save_artifact("ai_ready_scorecard", data, args.out_dir / "scorecard.json")
    except OSError as exc:
        raise InputError(f"cannot write scorecard in {args.out_dir}") from exc
    if args.json:
        cli_output.emit_leaf("scorecard build", card)
    else:
        print(card["badge"])
        print(f"Evidence and Markdown written to {args.out_dir}")


def _import_sandbox(args: Namespace) -> None:
    from dokimi.scorecard.sandbox import import_release

    data = import_release(args.scan, args.manifest, args.profile)
    try:
        artifact = save_artifact("release_check", data, args.out)
    except OSError:
        raise InputError("cannot write the imported release artifact") from None
    if args.json:
        cli_output.emit_leaf("scorecard import-sandbox", artifact)
    else:
        print(f"Release evidence written to {args.out}")


def register(sub) -> None:
    from dokimi.commands.scorecard_findings import register_findings, register_recheck

    root = sub.add_parser("scorecard", help="Build release and quarterly AI-Ready scorecards")
    leaves = root.add_subparsers(dest="scorecard_cmd", required=True)
    p = leaves.add_parser("build", help="Build a 12-action AI-Ready card from saved evidence",
                          description="[free] Exit 0 when a card is written, including a red card, and 2 for invalid inputs.")
    p.add_argument("product", nargs="?", help="Product name as written in the evidence")
    cli_flags.add(p, "coding_agent", "--profile", required=True, help="Delivery profile or pilot product id")
    cli_flags.add(p, "scorecard", "--component", help="Filter the agent and Choice evidence to one component")
    cli_flags.add(p, "scorecard", "--release", type=Path, help="Release check artifact for this profile")
    cli_flags.add(p, "scorecard", "--coverage", type=Path, help="Weighted eval coverage artifact with controls")
    cli_flags.add(p, "scorecard", "--agents", type=Path, help="Agent session and helper-effect artifact")
    cli_flags.add(p, "scorecard", "--choice", type=Path, help="Current Choice scan artifact")
    cli_flags.add(p, "scorecard", "--previous-choice", type=Path, action="append", default=[], help="Previous quarterly Choice artifacts")
    cli_flags.add(p, "scorecard", "--pilot", type=Path, help="Rebuild directly from the saved November pilot archive")
    cli_flags.add(p, "findings", "--findings", type=Path, help="Compiled findings.json for this profile")
    cli_flags.add(p, "output", "--out-dir", type=Path, required=True, help="Write JSON and Markdown to this new directory")
    cli_flags.add(p, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=_build, emits_cli_output=True, cli_kind="scorecard build")
    p = leaves.add_parser(
        "import-sandbox", help="Import one delivery profile from a Sandbox v0.4 scan",
        description="[free] Exit 0 when release evidence is written, or 2 on input or output errors.",
    )
    p.add_argument("scan", type=Path, help="Saved Sandbox scorecard.json")
    p.add_argument("manifest", type=Path, help="Product manifest used for the scan")
    cli_flags.add(p, "coding_agent", "--profile", required=True, help="Delivery profile from the manifest")
    cli_flags.add(p, "output", "--out", type=Path, required=True, help="Write release_check.v1 to this file")
    cli_flags.add(p, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=_import_sandbox, emits_cli_output=True, cli_kind="scorecard import-sandbox")
    register_findings(leaves)
    register_recheck(sub)
