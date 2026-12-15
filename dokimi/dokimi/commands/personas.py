# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""personas subcommand group: discover, approve."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.cli_model_ref import add_model_flag
from dokimi.cli_types import positive_usd
from dokimi.llm import CALLER_CHOICES
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER
from dokimi.artifacts import ArtifactValidationError
from dokimi.commands.datagen_rundir import (LeafRun, add_out_dir, copy_out, invalid_if_rejected, leaf_run, output_path,
                                            refuse_run_files)
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.personas.analyzer import PersonaAnalyzer
from dokimi.personas.generator import PersonaGenerator, ModelCallFailed, UnusableReply, check_can_generate, estimate_generation
from dokimi.files import InputError, read_json_input


def _usd_text(usd: float) -> str:
    """Dollars to six places, or in exponent form below 0.0001 (four places would show a small cost as zero)."""
    return f"${usd:.6f}" if usd == 0 or usd >= 0.0001 else f"${usd:.2e}"


def _print_estimate(est: dict) -> None:
    usd = est["usd"]
    price = f"~{_usd_text(usd)} at list prices" if usd is not None else "no list price for this model"
    print(f"Estimate: one generation call, ~{est['prompt_tokens']} prompt + {est['reply_tokens']} "
          f"reply tokens, {price}")


def _cap_refusal(max_usd: float | None, est: dict) -> str | None:
    """Why the one call is not made under ``--max-usd``, or None when it may be made."""
    if max_usd is None or (est["usd"] is not None and est["usd"] <= max_usd):
        return None
    if est["usd"] is None:
        return f"--max-usd {max_usd:g} cannot be enforced: the model has no list price"
    return f"--max-usd {max_usd:g} stops it before the call: estimated at {_usd_text(est['usd'])}"


def _gated(args: argparse.Namespace) -> bool:
    """Whether a dry run or a cap asks for the price first; a plain run neither prices nor builds it early."""
    return bool(args.dry_run or args.max_usd is not None)


def _early_generator(args: argparse.Namespace) -> PersonaGenerator | None:
    """A plain run's generator, built before any I/O so a missing LLM dependency fails first.

    A dry run or a cap runs the same checks without a client (so it fails where the real run would) and
    returns None: the generator is built later, only if the call may be made.
    """
    if not _gated(args):
        return PersonaGenerator(model=args.model, provider=args.provider)
    check_can_generate(args.provider)
    return None


def _pre_call_gate(args: argparse.Namespace, analysis: dict) -> tuple[bool, dict | None, str | None]:
    """Whether the one generation call may be made, its estimate and the refusal (or None). Under ``--dry-run``
    or a refused cap the estimate is printed and no call is made."""
    if not _gated(args):
        return True, None, None
    est = estimate_generation(args.product, analysis, args.model, args.provider)
    refusal = _cap_refusal(args.max_usd, est)
    if args.dry_run:
        # No client is built and no file is written: the prompt is priced, nothing is sent.
        _print_estimate(est)
        if args.max_usd is not None:
            print(f"Real run: {refusal or 'within --max-usd, the call would be made'}")
        print("Dry run: no model was called and nothing was written.")
        return False, est, refusal
    if refusal:
        _print_estimate(est)
        print(f"{refusal}; no call was made", file=sys.stderr)
        return False, est, refusal
    return True, est, None


def _generation_failure(what, exc, saved_analysis, est, calls) -> dict:
    """The failure outcome (the error's line breaks folded to spaces); the saved analysis, if any, is named."""
    written = f"no personas file was written; the analysis saved to {saved_analysis} is kept" \
        if saved_analysis else "nothing was written"
    detail = " ".join(f"{type(exc).__name__}: {exc}".split())
    stop = f"persona generation failed ({what}): {detail}; {written}"
    return dict(dry_run=False, est=est, refusal=None, output=None, count=None, stop=stop, write_error=False, calls=calls)


def _generate(generator, args, analysis, saved_analysis, est) -> dict:
    """The one generation call; a failed call or an unusable reply is a failure outcome, not an exit here."""
    try:
        return generator.generate_personas(library_name=args.product, analysis=analysis, target_count=args.count)
    except UnusableReply as exc:  # the reply came back but is not a persona document
        return _generation_failure(f"the reply of the model call to {args.model} was unusable", exc, saved_analysis, est, 1)
    except ModelCallFailed as exc:
        return _generation_failure(f"model call to {args.model}", exc.error, saved_analysis, est, 0)


def _save_analysis(analyzer, analysis: dict, analysis_path: Path, run: LeafRun | None) -> None:
    """The analysis save, before the paid call: nothing was spent yet, so a failure is an input error (exit 2) or
    a rejected artifact (exit 1, the run's cell ``invalid``)."""
    try:
        with invalid_if_rejected(run, "persona_analysis"):
            analyzer.save_analysis(analysis, analysis_path)
    except OSError as exc:
        raise InputError(f"cannot write {analysis_path}: {exc}") from exc
    except ArtifactValidationError as exc:
        print(f"Error: persona_analysis artifact rejected: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_FAILURE) from exc


def _save_after_call(generator, personas: dict, output_path: Path, est: dict | None) -> dict | None:
    """Save the personas after the paid call. A failure is an outcome that keeps the call's cost (the command and
    the document decide the exit), not an exit here. None when the save worked."""
    failed = {"dry_run": False, "est": est, "refusal": None, "output": None, "count": None}
    try:
        generator.save_personas(personas, output_path)
    except OSError as exc:
        return {**failed, "stop": f"cannot write {output_path}: {exc}", "write_error": True}
    except ArtifactValidationError as exc:  # save_artifact keeps the payload at <name>.rejected
        return {**failed, "stop": f"personas artifact rejected: {exc}", "write_error": False}
    return None


def _discover(args: argparse.Namespace) -> dict:
    """The discovery: analysis, the price gate, one generation call and the save. Returns what happened (the
    caller emits it); the human lines are printed here."""
    import os

    if not args.repo and not args.description:
        raise InputError("Either --repo or --description must be provided.")
    refuse_run_files(args)
    generator = _early_generator(args)
    analyzer = None

    if args.repo:
        # GitHub-based discovery
        github_token = args.github_token or os.getenv("GITHUB_TOKEN")
        analyzer = PersonaAnalyzer(github_token=github_token)
        print(f"Analyzing repository: {args.repo}")
        analysis = analyzer.analyze_repository(args.repo)
    else:
        # Description-only
        if args.save_analysis:
            print("⚠ --save-analysis is ignored in description-only mode.", file=sys.stderr)
        print(f"No repo — generating personas from description for '{args.product}'")
        analysis = PersonaAnalyzer.create_minimal_analysis(
            library_name=args.product,
            description=args.description,
        )

    may_call, est, refusal = _pre_call_gate(args, analysis)
    if not may_call:
        return {"dry_run": args.dry_run, "est": est, "refusal": refusal}
    if args.json and est is None:  # a plain run was not priced: the --json cost needs its estimate, before the call
        est = estimate_generation(args.product, analysis, args.model, args.provider)
    if generator is None:  # a capped run that may call: built before anything is written, as on a plain run
        generator = PersonaGenerator(model=args.model, provider=args.provider)
    source = "--repo" if args.repo else "--description"
    with leaf_run(args, leaf="personas discover", model=f"{args.provider}/{args.model}", task=args.product,
                  inputs={source: analysis}, settings={"count": args.count}) as run:
        outcome = _generate_and_save(args, generator, analyzer, analysis, est, run)
    copy_out(args, "personas", outcome["output"])
    return outcome


def _generate_and_save(args: argparse.Namespace, generator, analyzer, analysis: dict, est: dict | None,
                       run: LeafRun | None) -> dict:
    """The analysis save (--save-analysis), the one generation call and the personas save, in the run directory
    of --out-dir when given, whose cell it records: ``inconclusive`` with the personas saved, else ``infra_error``."""
    default = f"personas/{args.product}.json"
    saved_analysis: Path | None = None
    if args.repo and args.save_analysis:
        analysis_path = run.path("persona_analysis") if run is not None else \
            output_path(args, None, "personas", default).parent / f"{args.product}_analysis.json"
        _save_analysis(analyzer, analysis, analysis_path, run)
        saved_analysis = analysis_path
        print(f"✓ Saved analysis to {analysis_path}")

    # Generate personas
    print(f"Generating personas using {args.model}...")
    personas = _generate(generator, args, analysis, saved_analysis, est)

    out = output_path(args, run, "personas", default)
    failed = personas if "stop" in personas else _save_after_call(generator, personas, out, est)
    if failed is not None:
        if run is not None:  # a save the schema refused is invalid; a failed call or write, infra_error
            rejected = failed is not personas and not failed["write_error"]
            run.record("invalid" if rejected else "infra_error", failed["stop"])
        return failed
    count = len(personas["personas"])
    if run is not None:
        run.made(bool(count), f"{count} personas")

    print(f"\n✓ Generated {count} personas for {args.product}")
    print(f"✓ Saved to {out}")
    print("\nNext steps:")
    print(f"  1. Review: cat {out}")
    print("  2. Edit if needed")
    print(f"  3. Approve: dokimi eval personas validate --file {out}")
    return {"dry_run": False, "est": est, "refusal": None, "output": out, "count": count}


def _emit_discover(args: argparse.Namespace, outcome: dict) -> None:
    """The cli_output.v1 document of a --json run: the estimate for a dry run or a refusal, else the count."""
    from dokimi import cli_output

    kind = "eval personas discover"
    usd = outcome["est"]["usd"] if outcome["est"] else None
    if outcome["dry_run"] or outcome["refusal"]:
        data = {"dry_run": outcome["dry_run"], "estimate": outcome["est"], "refusal": outcome["refusal"]}
        refusal = None if outcome["dry_run"] else outcome["refusal"]  # a dry run exits 0 whatever the cap says
        cli_output.emit_estimate(kind, data, cap_usd=args.max_usd, refusal=refusal)
        return
    calls = outcome.get("calls", 1)  # a transport failure completed no call and spent nothing
    cost = cli_output.cost_of(spent_usd=usd if calls else 0.0, calls=calls, cap_usd=args.max_usd,
                              estimate_kind="estimate" if usd is not None and calls else None)
    if outcome.get("stop"):  # the generation ran and its personas were not saved: the document keeps the cost
        run_id = cli_output.current_run_id()
        if outcome.get("write_error"):
            cli_output.emit(cli_output.error_document(kind, "input", outcome["stop"], run_id=run_id,
                                                      reason=outcome["stop"], cost=cost))
        else:
            cli_output.emit(cli_output.envelope(kind, run_id=run_id, status="failed", reason=outcome["stop"],
                                                cost=cost))
        return
    cli_output.emit_leaf(kind, {"product": args.product, "count": outcome["count"]},
                         cost=cost, artifacts={"personas": str(outcome["output"])})


def cmd_personas_discover(args: argparse.Namespace) -> None:
    """Discover personas for a product by analyzing GitHub repo or a description."""
    if not args.json:
        outcome = _discover(args)
    else:
        from dokimi import cli_output

        with cli_output.quiet_stdout():  # the progress lines go to stderr: stdout holds only the document
            outcome = _discover(args)
        _emit_discover(args, outcome)
    if outcome.get("stop"):
        if outcome.get("write_error"):  # the document (--json) is out already: cli.main prints the message, exits 2
            raise InputError(outcome["stop"])
        print(f"Error: {outcome['stop']}", file=sys.stderr)
        raise SystemExit(EXIT_FAILURE)
    if outcome["refusal"] and not outcome["dry_run"]:
        raise SystemExit(EXIT_INCONCLUSIVE)


def cmd_personas_approve(args: argparse.Namespace) -> None:
    """Mark persona file as approved (ready for question generation)."""
    persona_file = Path(args.file)

    # Validate JSON structure
    personas = read_json_input(args.file, flag="--file")  # the raw argument: "" is refused, not read as "."

    required_keys = {"product", "personas"}
    if not isinstance(personas, dict):
        raise InputError("Invalid persona file. Expected a JSON object with keys: "
                         f"{sorted(required_keys)}")
    if not required_keys.issubset(personas.keys()):
        raise InputError(f"Invalid persona file. Missing keys: {required_keys - personas.keys()}")
    if not isinstance(personas["personas"], list):
        raise InputError("Invalid persona file. `personas` must be a list")

    # Check each persona
    for p in personas["personas"]:
        if not isinstance(p, dict):
            raise InputError(f"Invalid persona file. Each persona must be an object, got: {p!r}")
        required_fields = {"id", "name", "skill_level"}
        missing = required_fields - set(p.keys())
        if missing:
            raise InputError(f"Persona '{p.get('id', '?')}' missing fields: {missing}")

    print(f"✓ Validated {len(personas['personas'])} personas")
    print(f"✓ File approved: {persona_file}")
    print("\nReady for question generation:")
    print(f"  dokimi eval questions generate --product {personas['product']} --personas {persona_file}")


def register(eval_sub, positive_int) -> None:
    """Add `eval personas discover` and `eval personas validate` (#94 M1)."""
    personas_p = eval_sub.add_parser("personas", help="Persona discovery and management")
    personas_sub = personas_p.add_subparsers(dest="personas_cmd", required=True)

    # eval personas discover
    discover_p = personas_sub.add_parser("discover", help="Discover personas from a GitHub repo or product description")
    discover_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    discover_p.add_argument("--repo", default=None, help="GitHub repo (e.g., uxlfoundation/oneTBB). Optional if --description is given.")
    discover_p.add_argument("--description", default=None, help="Plain-text product description (used when --repo is not available).")
    cli_flags.add(discover_p, "output", "--out", dest="output", default=None,
                  help="Output file (default: personas/{product}.json; with --out-dir, a copy only when given)")
    add_out_dir(discover_p, "personas.v1.json (persona_analysis.v1.json with --save-analysis)")
    discover_p.add_argument("--count", type=int, default=5, help="Target number of personas (5-8)")
    add_model_flag(
        discover_p, "--model", dest="model", provider_dest="provider",
        providers=CALLER_CHOICES, default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help="LLM model for generation",
    )
    discover_p.add_argument("--github-token", default=None, help="GitHub token (or set GITHUB_TOKEN env)")
    discover_p.add_argument("--save-analysis", action="store_true", help="Save intermediate analysis JSON")
    cli_flags.add(discover_p, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="Read the repo and price the one generation call at list prices; call no model, "
                       "build no client, write nothing. Output paths are checked when writing files")
    cli_flags.add(discover_p, "spend", "--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                  help="Refuse before any call when the estimated list-price cost exceeds this (USD). Not a "
                       "metered cap yet: metering comes with #1183. Above it, or for a model with no list price, "
                       "no call is made and the command exits 3. The estimate is not the bill (default: no cap)")
    discover_p.add_argument("--json", action="store_true",
                            help="Print cli_output.v1 on stdout (the persona count under data; the estimate "
                                 "under a dry run or a refusal)")
    discover_p.set_defaults(func=cmd_personas_discover, emits_cli_output=True, cli_kind="eval personas discover")

    # eval personas validate
    approve_p = personas_sub.add_parser("validate", help="Validate and approve persona file")
    approve_p.add_argument("--file", required=True, help="Persona JSON file to approve")
    approve_p.set_defaults(func=cmd_personas_approve)
